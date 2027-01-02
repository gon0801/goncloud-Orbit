"""API de fabrica con Postgres real y frontera externa simulada."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import ahora_db
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.rows import tuple_row
from psycopg.types.json import Json
from test_fabrica_migracion import _ledger_producto, _producto, db_fabrica
from test_schema import _postgres_obligatorio_ausente, _test_dsn

from app import fabrica_plan as fp
from app import retiro_anuncios_reconcilia as ra_reconcilia
from app.api_write import HEADER_TOKEN
from tests.helpers.ventas_a2 import marca_ledger_fresco

pytestmark = pytest.mark.skipif(_postgres_obligatorio_ausente(), reason="sin Postgres")
TOKEN = "token-prueba-fabrica-local"
HEADERS = {HEADER_TOKEN: TOKEN}


def _modulos():
    assert importlib.util.find_spec("app.api_fabrica"), "falta el router de fabrica"
    from app import api_fabrica, fabrica_web

    return api_fabrica, fabrica_web


@pytest.fixture
def escenario(monkeypatch):
    api_fabrica, fw = _modulos()
    with db_fabrica("orbit_api_fabrica") as conn:
        migraciones = Path(__file__).resolve().parents[1] / "migrations"
        for nombre in (
            "0020_ads_producto_metrica.sql",
            "0022_disponibilidad_snapshot.sql",
            "0028_estimacion_venta.sql",
            "0049_jev_ads.sql",
            "0050_jev_revision_created_at.sql",
        ):
            conn.execute((migraciones / nombre).read_text(encoding="utf-8"))
        # Columnas de 0054 que lee `leer_margenes_vigentes` (la regla de Fabrica).
        conn.execute(
            "ALTER TABLE estimacion_escenario ADD COLUMN logistica_origen TEXT,"
            " ADD COLUMN miembro_product_id BIGINT,"
            " ADD COLUMN fee_variable NUMERIC(14, 4), ADD COLUMN fee_fijo NUMERIC(14, 4)"
        )
        conn.row_factory = tuple_row
        dsn = make_conninfo(_test_dsn(), dbname=conn.info.dbname)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        import os

        Path(os.environ["ORBIT_SECRETS_DIR"], "api_write_token").write_text(TOKEN)
        pid, lid = _producto(conn, sku="A", asin="B0AAAAAAAA", seller_sku="SA")
        _ledger_producto(conn, pid, hoy=dt.datetime.now(dt.UTC).date())
        sin, _ = _producto(conn, sku="B", asin="B0BBBBBBBB", seller_sku="SB")
        multiple, _ = _producto(conn, sku="C", asin="B0CCCCCCCC", seller_sku="SC")
        conn.execute(
            "INSERT INTO listing(product_id, platform, external_id, seller_sku) "
            "VALUES (%s,'amazon_mx','B0DDDDDDDD','SC2')",
            (multiple,),
        )
        conn.execute(
            "INSERT INTO config_version(label,settings) VALUES ('fabrica',%s)",
            (Json({"ads_target_fraccion_margen_amazon_mx": "0.5"}),),
        )
        conn.execute(
            "INSERT INTO keyword_biblioteca(tipo_producto,platform,texto,orders,origen) "
            "VALUES ('collar_perro','amazon_mx','collar',2,'manual')"
        )
        solicitud = {
            "plataforma": "amazon_mx",
            "tipo_producto": "collar_perro",
            "nombre_base": "Collar",
            "listing_ids": [lid],
            "objetivo": {"origen": "margen_medido"},
            "modo": "shadow",
            "parametros": {
                rol: {"budget": "120.00", "bid": "4.00"} for rol in fp.ROLES_ORDEN_CREACION
            },
        }
        app = FastAPI()
        app.include_router(api_fabrica.router)

        def prohibido(*args, **kwargs):
            raise AssertionError("ninguna llamada externa en estos tests")

        monkeypatch.setattr(fw.fm.AdsCredentials, "from_secrets_dir", prohibido)
        with TestClient(app) as cliente:
            yield cliente, conn, solicitud, fw, (pid, sin, multiple)


def _preview(cliente, solicitud):
    respuesta = cliente.post("/api/fabrica/plan", json=solicitud)
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def _crear(cliente, solicitud, huella):
    return cliente.post(
        "/api/fabrica/crear",
        headers=HEADERS,
        json={"solicitud": solicitud, "huella": huella, "confirmacion": "CREAR 5 CAMPAÑAS"},
    )


def _solicitud_v2(solicitud, listing_ids, *, objetivo=None):
    datos = dict(solicitud)
    datos["listing_ids"] = listing_ids
    datos["objetivo"] = objetivo or {"origen": "manual_lanzamiento", "acos_pct": "25.00"}
    return datos


def _motor_simulado(monkeypatch, fw, conn, *, error=False):
    llamadas = []

    def mutar(plan, huella, *, esperado, go, lote=None, **_kw):
        llamadas.append(lote)
        fw.fm._inserta_lote(conn, lote, plan, huella, go)
        conn.execute(
            "INSERT INTO fabrica_lote_paso(lote,orden,rol,recurso,request_payload,estado,"
            "external_id,ack,readback_estado) VALUES (%s,1,'category_exact','campaign',"
            "'{}','applied','externo-1',%s,'ENABLED')",
            (lote, Json({"access_token": TOKEN, "cuerpo": "ACK NO PUBLICO"})),
        )
        if error:
            fw.fm._sella_lote(conn, lote, "failed", f"ACK NO PUBLICO {TOKEN}")
            raise fw.fd.Abortar(f"ACK NO PUBLICO {TOKEN}")
        fw.fm._sella_lote(conn, lote, "applied", None)
        return 0

    monkeypatch.setattr(fw.fm, "mutar", mutar)
    return llamadas


def test_catalogo_no_inventa_margenes_y_abre_multilisting_por_publicacion(escenario):
    cliente, _, _, _, ids = escenario
    respuesta = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx")
    assert respuesta.status_code == 200
    data = respuesta.json()
    assert data["moneda"] == "MXN" and data["tipos_producto"] == ["collar_perro"]
    filas = data["productos"]
    assert [p["id"] for p in filas] == list(ids)
    assert "elegible" not in filas[0] and "margen_neto_pct" not in filas[0]
    assert filas[0]["publicaciones"][0]["elegible"]
    assert filas[0]["publicaciones"][0]["margen_neto_pct"] == "40.00000000000000000"
    assert filas[0]["publicaciones"][0]["dias_con_venta"] == 70
    assert filas[0]["publicaciones"][0]["ventana_desde"]
    assert filas[0]["publicaciones"][0]["ventana_hasta"]
    assert filas[1]["publicaciones"][0]["margen_neto_pct"] is None
    assert filas[1]["publicaciones"][0]["elegible"]
    assert "margen" in filas[1]["publicaciones"][0]["motivos"][0].lower()
    assert all(publicacion["elegible"] for publicacion in filas[2]["publicaciones"])


def test_catalogo_identifica_todas_las_publicaciones_por_plataforma(escenario):
    cliente, conn, _, _, ids = escenario
    conn.execute("UPDATE product SET name = 'Nombre interno' WHERE id = %s", (ids[2],))
    conn.execute(
        "INSERT INTO listing(product_id,platform,external_id,seller_sku) "
        "VALUES (%s,'amazon_us','B0EEEEEEEE','SKU-US')",
        (ids[2],),
    )
    mx = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx").json()["productos"][2]
    assert mx["nombre"] == "Nombre interno"
    assert [(p["asin"], p["seller_sku"], p["url"]) for p in mx["publicaciones"]] == [
        ("B0CCCCCCCC", "SC", "https://www.amazon.com.mx/dp/B0CCCCCCCC"),
        ("B0DDDDDDDD", "SC2", "https://www.amazon.com.mx/dp/B0DDDDDDDD"),
    ]
    assert all(publicacion["elegible"] for publicacion in mx["publicaciones"])
    us = cliente.get("/api/fabrica/catalogo?plataforma=amazon_us").json()["productos"][0]
    assert [(p["asin"], p["seller_sku"], p["url"]) for p in us["publicaciones"]] == [
        ("B0EEEEEEEE", "SKU-US", "https://www.amazon.com/dp/B0EEEEEEEE"),
    ]
    conn.execute(
        "UPDATE listing SET external_id = 'javascript:alert(1)' WHERE platform='amazon_us'"
    )
    invalido = cliente.get("/api/fabrica/catalogo?plataforma=amazon_us").json()["productos"][0]
    assert invalido["publicaciones"][0]["url"] is None
    assert not invalido["publicaciones"][0]["elegible"]
    assert "ASIN invalido." in invalido["publicaciones"][0]["motivos"]
    conn.execute("UPDATE listing SET external_id = 'A0AAAAAAAA' WHERE platform='amazon_us'")
    catalogo_us = cliente.get("/api/fabrica/catalogo?plataforma=amazon_us").json()
    fuera_de_patron = catalogo_us["productos"][0]
    assert not fuera_de_patron["publicaciones"][0]["elegible"]
    assert "ASIN invalido." in fuera_de_patron["publicaciones"][0]["motivos"]


def test_preview_solo_lectura_sin_amazon_y_con_dinero_string(escenario):
    cliente, conn, solicitud, _, _ = escenario
    vista = _preview(cliente, solicitud)
    assert vista["lote"] == "web-" + vista["huella"]
    assert len(vista["campanas"]) == 5
    assert vista["presupuesto_diario_total"] == "600.00"
    assert vista["plan"]["objetivo"]["acos_pct"] == "20.00"
    assert vista["plan"]["semillas"]["keywords"] == ["collar"]
    assert all(p["budget"] == "120.00" and p["bid"] == "4.00" for p in vista["campanas"])
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_preview_v2_acepta_sin_margen_y_varios_listings_sin_escribir(escenario):
    cliente, conn, solicitud, _, ids = escenario
    listing_sin_margen = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[1],)
    ).fetchone()[0]
    listing_multiple = [
        fila[0]
        for fila in conn.execute(
            "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx' ORDER BY id",
            (ids[2],),
        ).fetchall()
    ]
    vista = _preview(cliente, _solicitud_v2(solicitud, [listing_sin_margen, *listing_multiple]))
    assert vista["plan"]["schema_version"] == 2
    assert vista["plan"]["objetivo"] == {
        "origen": "manual_lanzamiento",
        "acos_pct": "25.00",
        "procedencia": "manual_lanzamiento confirmado",
        "fraccion": None,
        "derivado": None,
    }
    assert [p["margen_neto_pct"] for p in vista["plan"]["publicaciones"]] == [None, None, None]
    assert len({p["product_id"] for p in vista["plan"]["publicaciones"]}) == 2
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_preview_v2_rechaza_sku_duplicado_sin_escribir(escenario):
    cliente, conn, solicitud, _, ids = escenario
    conn.execute(
        "UPDATE listing SET seller_sku = 'DUPLICADO' "
        "WHERE product_id = %s AND platform = 'amazon_mx'",
        (ids[2],),
    )
    multiples = [
        fila[0]
        for fila in conn.execute(
            "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx' ORDER BY id",
            (ids[2],),
        ).fetchall()
    ]
    respuesta = cliente.post("/api/fabrica/plan", json=_solicitud_v2(solicitud, multiples))
    assert respuesta.status_code == 422
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_preview_v2_rechaza_manual_fuera_de_forma_sin_mutar(escenario):
    cliente, conn, solicitud, _, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    invalida = _solicitud_v2(
        solicitud,
        [listing],
        objetivo={"origen": "manual_lanzamiento", "acos_pct": "25.123"},
    )
    assert cliente.post("/api/fabrica/plan", json=invalida).status_code == 422
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


@pytest.mark.parametrize("valor", ["0", "70"])
def test_preview_v2_rechaza_manual_fuera_de_banda(escenario, valor):
    """A1: manual 0 y 70 por el formulario/API → 422 con el mensaje de la
    banda (el MISMO de CLI y nucleo), sin escribir lote."""
    cliente, conn, solicitud, fw, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    v2 = _solicitud_v2(
        solicitud, [listing], objetivo={"origen": "manual_lanzamiento", "acos_pct": valor}
    )
    respuesta = cliente.post("/api/fabrica/plan", json=v2)
    assert respuesta.status_code == 422
    assert "entre 10 % y 45 %" in respuesta.json()["detail"]["mensaje"]
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


@pytest.mark.parametrize("valor", ["0", "70"])
def test_bids_sugeridos_rechaza_manual_fuera_de_banda(escenario, valor):
    """F2 AI-review PR #381: sugerir_bids valida la banda igual que el alta
    (antes 422 en el API; sin el fix pasaba y alteraba las semillas exactas).
    Falla antes de credenciales/Amazon: sin mocks de red."""
    cliente, conn, solicitud, fw, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    with pytest.raises(HTTPException) as exc:
        fw.sugerir_bids(
            conn,
            {
                "plataforma": "amazon_mx",
                "tipo_producto": "collar_perro",
                "listing_ids": [listing],
                "objetivo": {"origen": "manual_lanzamiento", "acos_pct": valor},
            },
        )
    assert exc.value.status_code == 422
    assert "entre 10 % y 45 %" in exc.value.detail["mensaje"]


def test_bids_sugeridos_rechaza_manual_fuera_de_forma(escenario):
    """F2 AI-review PR #381 (resto): 25.123 en banda pero con 3 decimales →
    422 NUMERIC (igual que /plan), antes de tocar Amazon."""
    cliente, conn, solicitud, fw, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    with pytest.raises(HTTPException) as exc:
        fw.sugerir_bids(
            conn,
            {
                "plataforma": "amazon_mx",
                "tipo_producto": "collar_perro",
                "listing_ids": [listing],
                "objetivo": {"origen": "manual_lanzamiento", "acos_pct": "25.123"},
            },
        )
    assert exc.value.status_code == 422
    assert "NUMERIC" in exc.value.detail["mensaje"]


def test_reenvio_v2_reordena_listings_y_no_duplica_mutacion(escenario, monkeypatch):
    cliente, conn, solicitud, fw, ids = escenario
    listing_ids = [
        fila[0]
        for fila in conn.execute(
            "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx' ORDER BY id",
            (ids[2],),
        ).fetchall()
    ]
    v2 = _solicitud_v2(solicitud, list(reversed(listing_ids)))
    vista = _preview(cliente, v2)
    llamadas = _motor_simulado(monkeypatch, fw, conn)
    primera = _crear(cliente, v2, vista["huella"])
    v2["listing_ids"] = listing_ids
    segunda = _crear(cliente, v2, vista["huella"])
    assert primera.status_code == segunda.status_code == 200
    assert primera.json() == segunda.json()
    assert llamadas == [vista["lote"]]


@pytest.mark.parametrize(
    "valor", [1.5, True, "NaN", "Infinity", "1e99999", "0", "-1", "1.001", "9999999999999"]
)
def test_montos_invalidos_se_rechazan_sin_escribir(escenario, valor):
    cliente, conn, solicitud, _, _ = escenario
    solicitud["parametros"]["category_exact"]["budget"] = valor
    r = cliente.post("/api/fabrica/plan", json=solicitud)
    assert r.status_code == 422
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_arreglos04_w_n_la_previa_avisa_y_ya_no_rechaza(escenario):
    """W-N: sin campanas activas, 20000 MXN da 200 con aviso por el numero
    fijo; ya no hay 422 por presupuesto."""
    cliente, conn, solicitud, _, _ = escenario
    solicitud["parametros"]["category_exact"]["budget"] = "20000"
    r = cliente.post("/api/fabrica/plan", json=solicitud)
    assert r.status_code == 200, r.text
    vista = r.json()
    assert len(vista["avisos_presupuesto"]) == 1
    aviso = vista["avisos_presupuesto"][0]
    assert "20,000.00 MXN" in aviso
    assert "no tienes campañas activas en MXN" in aviso
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def _siembra_p90(conn, cuantas=3, monto="150"):
    """Campanas ENABLED con P90 de 150 MXN para la referencia de W-N."""
    import datetime as _dt
    from decimal import Decimal as _Decimal

    from app.ads.campana_config import ConfigCampana, guarda_config

    for indice in range(cuantas):
        externa = f"c-p90-{indice}"
        entidad = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id)"
            " VALUES ('amazon_mx', 'campaign', %s) RETURNING id",
            (externa,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
            " VALUES (%s, 'ENABLED', now())",
            (entidad,),
        )
        guarda_config(
            conn,
            "amazon_mx",
            [ConfigCampana(externa, _Decimal(monto), "MXN", None, 0, 0, 0, None)],
            _dt.datetime.now(_dt.UTC),
        )


def test_arreglos04_w_n_la_previa_de_la_fabrica_avisa_contra_tus_campanas(escenario):
    """W-N: con tres ENABLED de 150 MXN el P90 es 150.00; una campana de
    1500 avisa en una sola linea que la nombra contra 9 de cada 10."""
    cliente, conn, solicitud, _, _ = escenario
    _siembra_p90(conn)
    solicitud["parametros"]["category_exact"]["budget"] = "1500"
    r = cliente.post("/api/fabrica/plan", json=solicitud)
    assert r.status_code == 200, r.text
    vista = r.json()
    assert len(vista["avisos_presupuesto"]) == 1
    aviso = vista["avisos_presupuesto"][0]
    nombre = next(c["nombre"] for c in vista["campanas"] if c["rol"] == "category_exact")
    assert aviso.startswith(nombre + ": ")
    assert "9 de cada 10" in aviso and "150.00 MXN" in aviso


def test_arreglos04_w_n_crear_sin_confirmar_no_crea_nada(escenario):
    """W-N: el segundo paso recalcula el aviso; sin acepto_presupuesto_alto
    da 422 con falta_confirmar y no inserta lote; una huella vieja da 409
    antes que 422."""
    cliente, conn, solicitud, _, _ = escenario
    _siembra_p90(conn)
    solicitud["parametros"]["category_exact"]["budget"] = "1500"
    vista = _preview(cliente, solicitud)
    r = cliente.post(
        "/api/fabrica/crear",
        headers=HEADERS,
        json={
            "solicitud": solicitud,
            "huella": vista["huella"],
            "confirmacion": "CREAR 5 CAMPAÑAS",
        },
    )
    assert r.status_code == 422, r.text
    detalle = r.json()["detail"]
    assert detalle["falta_confirmar"] is True
    assert "Falta confirmar" in detalle["mensaje"]
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0

    vieja = cliente.post(
        "/api/fabrica/crear",
        headers=HEADERS,
        json={"solicitud": solicitud, "huella": "0" * 64, "confirmacion": "CREAR 5 CAMPAÑAS"},
    )
    assert vieja.status_code == 409, vieja.text
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


@pytest.mark.parametrize(
    "cambio",
    [
        {"listing_ids": [1, 1]},
        {"listing_ids": [True]},
        {"listing_ids": [0]},
        {"listing_ids": ["1"]},
        {"listing_ids": []},
        {"productos": [1]},
        {"modo": "off"},
        {"nombre_base": " "},
        {"tipo_producto": "BAD"},
        {"token": TOKEN},
    ],
)
def test_solicitud_invalida_no_filtra_input(escenario, cambio):
    cliente, _, solicitud, _, _ = escenario
    solicitud.update(cambio)
    r = cliente.post("/api/fabrica/plan", json=solicitud)
    assert r.status_code == 422
    assert TOKEN not in r.text


def test_auth_antes_de_conectar_admin(escenario, monkeypatch):
    cliente, _, solicitud, fw, _ = escenario

    def prohibido(*args, **kwargs):
        raise AssertionError("conexion antes de auth")

    monkeypatch.setattr(fw, "connect", prohibido)
    for path in (
        "crear",
        "lotes/web-falso/pausar",
        "lotes/web-falso/reconciliar",
        "lotes/web-falso/registrar",
    ):
        r = cliente.post(f"/api/fabrica/{path}?x-orbit-token={TOKEN}", json={})
        assert r.status_code == 401
    r = cliente.post(
        "/api/fabrica/crear",
        json={"solicitud": solicitud, "huella": "a" * 64, "confirmacion": "CREAR 5 CAMPAÑAS"},
    )
    assert r.status_code == 401


def test_huella_obsoleta_y_confirmacion_invalida_no_crean(escenario):
    cliente, conn, solicitud, _, _ = escenario
    vista = _preview(cliente, solicitud)
    solicitud["nombre_base"] = "Otro nombre"
    r = _crear(cliente, solicitud, vista["huella"])
    assert r.status_code == 409 and r.json()["detail"]["lote"] == vista["lote"]
    r = cliente.post(
        "/api/fabrica/crear",
        headers=HEADERS,
        json={"solicitud": solicitud, "huella": vista["huella"], "confirmacion": "crear"},
    )
    assert r.status_code == 422
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_reenvio_consulta_lote_durable_aun_si_cambian_datos(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)
    llamadas = _motor_simulado(monkeypatch, fw, conn)
    primero = _crear(cliente, solicitud, vista["huella"])
    assert primero.status_code == 200, primero.text
    conn.execute("INSERT INTO config_version(label, settings) VALUES ('sin config', '{}')")
    segundo = _crear(cliente, solicitud, vista["huella"])
    assert segundo.status_code == 200 and segundo.json() == primero.json()
    assert llamadas == [vista["lote"]]
    assert primero.json()["pasos"][0]["external_id"] == "externo-1"
    assert "ACK NO PUBLICO" not in primero.text and TOKEN not in primero.text
    items = cliente.get("/api/fabrica/lotes?plataforma=amazon_mx").json()["items"]
    assert len(items) == 1 and "pasos" not in items[0]


def test_error_conserva_lote_y_reenvio_no_recrea(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)
    llamadas = _motor_simulado(monkeypatch, fw, conn, error=True)
    r = _crear(cliente, solicitud, vista["huella"])
    assert r.status_code == 409
    assert r.json()["detail"]["lote"] == vista["lote"]
    assert TOKEN not in r.text and "ACK NO PUBLICO" not in r.text
    detalle = cliente.get("/api/fabrica/lotes/" + vista["lote"])
    assert detalle.status_code == 200 and detalle.json()["estado"] == "failed"
    assert TOKEN not in detalle.text and "ACK NO PUBLICO" not in detalle.text
    assert _crear(cliente, solicitud, vista["huella"]).status_code == 200
    assert llamadas == [vista["lote"]]


def test_fallo_previo_a_insert_no_pierde_intento(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)

    def falla(*args, **kwargs):
        raise OSError("credencial privada")

    monkeypatch.setattr(fw.fm, "mutar", falla)
    r = _crear(cliente, solicitud, vista["huella"])
    assert r.status_code == 503
    assert conn.execute("SELECT estado FROM fabrica_lote").fetchone()[0] == "failed"
    assert cliente.get("/api/fabrica/lotes/" + vista["lote"]).status_code == 200


def test_lock_sesion_serializa_creacion_y_todas_las_acciones(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)
    dentro = threading.Event()
    liberar = threading.Event()

    def bloqueado(plan, huella, *, esperado, go, lote=None, **_kw):
        fw.fm._inserta_lote(conn, lote, plan, huella, go)
        dentro.set()
        assert liberar.wait(8)
        fw.fm._sella_lote(conn, lote, "applied", None)
        return 0

    monkeypatch.setattr(fw.fm, "mutar", bloqueado)
    with ThreadPoolExecutor(max_workers=1) as pool:
        futuro = pool.submit(_crear, cliente, solicitud, vista["huella"])
        try:
            assert dentro.wait(8)
            assert _crear(cliente, solicitud, vista["huella"]).status_code == 409
            for accion in ("pausar", "reconciliar", "registrar"):
                r = cliente.post(
                    f"/api/fabrica/lotes/{vista['lote']}/{accion}",
                    headers=HEADERS,
                    json={"confirmacion": accion.upper() + " GRUPO"},
                )
                assert r.status_code == 409
        finally:
            liberar.set()
        assert futuro.result(timeout=8).status_code == 200
    assert _crear(cliente, solicitud, vista["huella"]).status_code == 200


def test_acciones_reutilizan_motor_y_desarmado_no_resucita(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)
    llamadas = _motor_simulado(monkeypatch, fw, conn, error=True)
    _crear(cliente, solicitud, vista["huella"])
    ejecutadas = []

    def reconciliar(*, lote=None, plataforma=None):
        ejecutadas.append(("reconciliar", lote, plataforma))
        return 0

    def registrar(lote):
        ejecutadas.append(("registrar", lote))
        fw.fm._sella_lote(conn, lote, "applied", None)
        return 0

    def pausar(lote, *, acepto_mutacion_real, go):
        ejecutadas.append(("pausar", lote, acepto_mutacion_real))
        fw.fm._sella_lote(conn, lote, "desarmado", None)
        return 0

    monkeypatch.setattr(fw.fl, "reconciliar_lote", reconciliar)
    monkeypatch.setattr(fw.fl, "registrar_lote", registrar)
    monkeypatch.setattr(fw.fl, "desarmar_lote", pausar)
    for accion in ("reconciliar", "registrar", "pausar"):
        r = cliente.post(
            f"/api/fabrica/lotes/{vista['lote']}/{accion}",
            headers=HEADERS,
            json={"confirmacion": accion.upper() + " GRUPO"},
        )
        assert r.status_code == 200, r.text
    assert len(ejecutadas) == 3 and llamadas == [vista["lote"]]
    for accion in ("reconciliar", "registrar"):
        r = cliente.post(
            f"/api/fabrica/lotes/{vista['lote']}/{accion}",
            headers=HEADERS,
            json={"confirmacion": accion.upper() + " GRUPO"},
        )
        assert r.status_code == 409
    assert len(ejecutadas) == 3


def test_lote_inexistente_404_y_plataforma_invalida_422(escenario):
    cliente, _, _, _, _ = escenario
    assert cliente.get("/api/fabrica/lotes/no-existe").status_code == 404
    for ruta in ("catalogo", "lotes"):
        assert cliente.get(f"/api/fabrica/{ruta}?plataforma=mercadolibre").status_code == 422


def test_router_fabrica_publicado():
    _modulos()


def test_endpoint_bids_sugeridos_valida_entrada_y_devuelve_motor(escenario, monkeypatch):
    cliente, _, _, fw, ids = escenario
    visto = []

    def sugerir(conn, solicitud):
        visto.append(solicitud)
        return {"fuente": "amazon_v4", "roles": {"category_exact": {"bid": "9.80"}}}

    monkeypatch.setattr(fw, "sugerir_bids", sugerir)
    respuesta = cliente.post(
        "/api/fabrica/bids-sugeridos",
        json={
            "plataforma": "amazon_mx",
            "tipo_producto": "collar_perro",
            "listing_ids": [ids[0]],
            "objetivo": {"origen": "manual_lanzamiento", "acos_pct": "25.00"},
        },
    )
    assert respuesta.status_code == 200
    assert respuesta.json()["roles"]["category_exact"]["bid"] == "9.80"
    assert visto[0]["listing_ids"] == [ids[0]]


def test_preview_firma_procedencia_y_terna_amazon(escenario):
    cliente, _, solicitud, _, _ = escenario
    solicitud["parametros"]["category_phrase"].update(
        {
            "fuente_bid": "amazon_v4",
            "recomendaciones": [
                {
                    "tipo": "KEYWORD_PHRASE_MATCH",
                    "valor": "collar",
                    "minimo": "3.00",
                    "sugerido": "4.00",
                    "maximo": "5.00",
                }
            ],
        }
    )
    vista = _preview(cliente, solicitud)
    parametro = vista["plan"]["parametros"]["category_phrase"]
    assert parametro["fuente_bid"] == "amazon_v4"
    assert parametro["recomendaciones"][0]["sugerido"] == "4.00"
    frase = next(c for c in vista["campanas"] if c["rol"] == "category_phrase")
    assert frase["fuente_bid"] == "amazon_v4"
    assert vista["bids"]["category_phrase"] == [
        {
            "tipo": "KEYWORD_PHRASE_MATCH",
            "valor": "collar",
            "minimo": "3.00",
            "sugerido": "4.00",
            "maximo": "5.00",
            "bid_efectivo": "4.00",
            "fuente": "amazon_v4",
        }
    ]


def test_preview_rechaza_cobertura_obsoleta_como_422(escenario):
    cliente, _, solicitud, _, _ = escenario
    solicitud["parametros"]["category_phrase"].update(
        {
            "fuente_bid": "amazon_v4",
            "recomendaciones": [
                {
                    "tipo": "KEYWORD_PHRASE_MATCH",
                    "valor": "semilla anterior",
                    "minimo": "3.00",
                    "sugerido": "4.00",
                    "maximo": "5.00",
                }
            ],
        }
    )

    respuesta = cliente.post("/api/fabrica/plan", json=solicitud)

    assert respuesta.status_code == 422
    assert "semillas vigentes" in respuesta.json()["detail"]["mensaje"]


@pytest.mark.parametrize("plan_ilegible", [{"schema_version": 2}, ["no es objeto"], {}, []])
def test_detalle_lote_con_plan_ilegible_conserva_estado_y_pasos(escenario, plan_ilegible):
    cliente, conn, _, _, _ = escenario
    conn.execute(
        "INSERT INTO fabrica_lote"
        " (lote,platform,tipo_producto,nombre_base,go_literal,huella,plan,modo_goal,estado)"
        " VALUES ('plan-ilegible','amazon_mx','collar_perro','Collar','go','sha',%s,"
        " 'shadow','failed')",
        (Json(plan_ilegible),),
    )
    conn.execute(
        "INSERT INTO fabrica_lote_paso(lote,orden,rol,recurso,request_payload,estado)"
        " VALUES ('plan-ilegible',1,'category_exact','campaign','{}','failed')"
    )
    conn.commit()

    respuesta = cliente.get("/api/fabrica/lotes/plan-ilegible")

    assert respuesta.status_code == 200
    assert respuesta.json()["estado"] == "failed"
    assert respuesta.json()["plan"] is None
    assert respuesta.json()["bids"] is None
    assert len(respuesta.json()["pasos"]) == 1


def test_bids_sugeridos_reales_dejan_manual_un_rol_sin_objetivos(escenario, monkeypatch):
    cliente, conn, _, fw, ids = escenario
    listing_id = conn.execute("SELECT id FROM listing WHERE product_id = %s", (ids[0],)).fetchone()[
        0
    ]

    class Respuesta:
        def __init__(self, cuerpo):
            self.cuerpo = cuerpo

        def json(self):
            filas = []
            for expresion in self.cuerpo["targetingExpressions"]:
                sugerido = {
                    "CLOSE_MATCH": "2.00",
                    "LOOSE_MATCH": "4.00",
                    "SUBSTITUTES": "6.00",
                    "COMPLEMENTS": "8.00",
                }.get(expresion["type"], "4.00")
                filas.append(
                    {
                        "targetingExpression": expresion,
                        "bidValues": [
                            {"suggestedBid": sugerido},
                            {"suggestedBid": sugerido},
                            {"suggestedBid": sugerido},
                        ],
                    }
                )
            return {"bidRecommendations": [{"bidRecommendationsForTargetingExpressions": filas}]}

    class ClienteAds:
        @staticmethod
        def recommend_bids(cuerpo, *, profile_id):
            assert profile_id == 101
            return Respuesta(cuerpo)

    monkeypatch.setattr(fw.AdsCredentials, "from_secrets_dir", lambda: object())
    monkeypatch.setattr(fw, "AdsClient", lambda credenciales: ClienteAds())
    monkeypatch.setattr(fw.fm, "_perfiles", lambda cliente_ads: {"amazon_mx": 101})
    respuesta = cliente.post(
        "/api/fabrica/bids-sugeridos",
        json={
            "plataforma": "amazon_mx",
            "tipo_producto": "collar_perro",
            "listing_ids": [listing_id],
            "objetivo": {"origen": "manual_lanzamiento", "acos_pct": "25.00"},
        },
    )
    assert respuesta.status_code == 200, respuesta.text
    roles = respuesta.json()["roles"]
    assert roles["category_phrase"]["bid"] == "4.00"
    assert roles["category_phrase"]["recomendaciones"][0]["bid_efectivo"] == "4.00"
    assert roles["auto_discovery"]["bid"] == "5.00"
    assert {r["bid_efectivo"] for r in roles["auto_discovery"]["recomendaciones"]} == {"5.00"}
    assert roles["category_exact"]["disponible"] is False
    assert roles["product_targeting"]["disponible"] is False


def test_detalle_incierto_advierte_no_recrear_y_no_expone_respuesta(escenario, monkeypatch):
    cliente, conn, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)

    def incierto(plan, huella, *, esperado, go, lote=None, **_kw):
        fw.fm._inserta_lote(conn, lote, plan, huella, go)
        conn.execute(
            "INSERT INTO fabrica_lote_paso(lote,orden,rol,recurso,request_payload,estado) "
            "VALUES (%s,1,'category_exact','campaign','{}','planeado')",
            (lote,),
        )
        raise fw.fd.Abortar("respuesta externa privada")

    monkeypatch.setattr(fw.fm, "mutar", incierto)
    assert _crear(cliente, solicitud, vista["huella"]).status_code == 409
    detalle = cliente.get("/api/fabrica/lotes/" + vista["lote"]).json()
    assert "incierto" in detalle["detalle"].lower()
    assert "consola" in detalle["detalle"].lower()
    assert "repetir" in detalle["detalle"].lower()
    listado = cliente.get("/api/fabrica/lotes?plataforma=amazon_mx").json()
    assert listado["items"][0]["detalle"] == detalle["detalle"]


def test_fallo_sin_pasos_informa_revision_configuracion(escenario, monkeypatch):
    cliente, _, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)

    def falla(*args, **kwargs):
        raise OSError("configuracion privada")

    monkeypatch.setattr(fw.fm, "mutar", falla)
    _crear(cliente, solicitud, vista["huella"])
    r = cliente.get("/api/fabrica/lotes/" + vista["lote"])
    assert "configuración" in r.json()["detalle"].lower()
    assert "no se registraron pasos" in r.json()["detalle"].lower()


def test_setting_ausente_es_503_y_tipo_nuevo_es_valido(escenario):
    cliente, conn, solicitud, _, _ = escenario
    solicitud["tipo_producto"] = "tipo_nuevo"
    assert _preview(cliente, solicitud)["plan"]["tipo_producto"] == "tipo_nuevo"
    conn.execute("INSERT INTO config_version(label,settings) VALUES ('sin setting','{}')")
    r = cliente.post("/api/fabrica/plan", json=solicitud)
    assert r.status_code == 503


def test_configuracion_motor_ausente_es_503_con_lote_recuperable(escenario, monkeypatch):
    cliente, _, solicitud, fw, _ = escenario
    vista = _preview(cliente, solicitud)

    def sin_configuracion(*args, **kwargs):
        raise fw.fd.Abortar("ORBIT_DSN_INGEST no esta en el entorno")

    monkeypatch.setattr(fw.fm, "mutar", sin_configuracion)
    r = _crear(cliente, solicitud, vista["huella"])
    assert r.status_code == 503
    assert r.json()["detail"]["lote"] == vista["lote"]
    assert cliente.get("/api/fabrica/lotes/" + vista["lote"]).status_code == 200


def _listing_mx(conn, product_id):
    return conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx' ORDER BY id",
        (product_id,),
    ).fetchone()[0]


def _margen(listing_id, **overrides):
    from decimal import Decimal

    from app.estimacion_reader import MargenVigente

    datos = dict(
        listing_id=listing_id,
        escenario_id=99,
        situacion="vigente",
        observada_en=dt.datetime(2026, 9, 8, 12, 0, tzinfo=dt.UTC),
        estado="disponible",
        motivos=(),
        formula_version="S3",
        contribucion=Decimal("42.5000"),
        contribucion_pct=Decimal("36.6379"),
        moneda="MXN",
        canal="fba",
        logistica_origen=None,
        componentes=[],
        fee_variable=None,
        fee_fijo=None,
        fee_observation_id=None,
        oferta_observation_id=None,
        valoracion_date=dt.date(2026, 9, 8),
        politica_version_id=3,
        exclusiones=(),
        canonical_input={
            "resultado": {
                "estado": "disponible",
                "contribucion": "42.5000",
                "contribucion_pct": "36.6379",
            }
        },
        procedencia=None,
    )
    datos.update(overrides)
    return MargenVigente(**datos)


def test_catalogo_y_evaluacion_estimacion_mismo_snapshot(escenario, monkeypatch):
    cliente, conn, _, fw, ids = escenario
    lid = _listing_mx(conn, ids[0])
    as_of = dt.datetime(2026, 9, 8, 18, 0, tzinfo=dt.UTC)
    llamadas = []

    def fake_leer(_conn, listing_ids, *, as_of):
        llamadas.append((tuple(listing_ids), as_of))
        return {lid: _margen(lid)} if lid in listing_ids else {}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)

    class _Reloj(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return as_of

    monkeypatch.setattr(fw.dt, "datetime", _Reloj)
    cat = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx")
    eva = cliente.get("/api/fabrica/evaluacion?plataforma=amazon_mx")
    assert cat.status_code == eva.status_code == 200, (cat.text, eva.text)
    assert cat.json()["as_of"] == as_of.isoformat()
    assert eva.json()["as_of"] == as_of.isoformat()
    pub_cat = next(
        p for prod in cat.json()["productos"] for p in prod["publicaciones"] if p["id"] == lid
    )
    pub_eva = next(p for p in eva.json()["publicaciones"] if p["listing_id"] == lid)
    for pub in (pub_cat, pub_eva):
        est = pub["estimacion"]
        assert est["snapshot_id"] == 99
        assert est["estado"] == "disponible"
        assert est["contribucion"] == "42.5000"
        assert est["contribucion_pct"] == "36.6379"
    assert pub_cat["estimacion"]["snapshot_id"] == pub_eva["estimacion"]["snapshot_id"]
    assert pub_cat["estimacion"]["estado"] == pub_eva["estimacion"]["estado"]
    assert pub_cat["estimacion"]["contribucion"] == pub_eva["estimacion"]["contribucion"]
    assert pub_cat["margen_neto_pct"] == "40.00000000000000000"
    assert "economia" in pub_eva
    assert [as_of for _ids, as_of in llamadas] == [as_of, as_of]


def test_evaluacion_reutiliza_as_of_de_catalogo(escenario, monkeypatch):
    """El cliente puede fijar el mismo corte sin depender de datetime.now.

    La ventana Ads sigue el reloj del segundo GET, no el as_of historico.
    """
    cliente, conn, _, fw, ids = escenario
    lid = _listing_mx(conn, ids[0])
    corte_catalogo = dt.datetime(2026, 9, 8, 18, 0, tzinfo=dt.UTC)
    reloj_eva = dt.datetime(2026, 9, 10, 19, 0, tzinfo=dt.UTC)
    llamadas = []

    def fake_leer(_conn, listing_ids, *, as_of):
        llamadas.append(as_of)
        return {lid: _margen(lid)} if lid in listing_ids else {}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)

    class _Reloj(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return corte_catalogo

    monkeypatch.setattr(fw.dt, "datetime", _Reloj)
    cat = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx")
    assert cat.status_code == 200
    as_of_iso = cat.json()["as_of"]
    monkeypatch.setattr(
        fw.dt,
        "datetime",
        type(
            "_Reloj2",
            (dt.datetime,),
            {"now": classmethod(lambda cls, tz=None: reloj_eva)},
        ),
    )
    eva = cliente.get(
        "/api/fabrica/evaluacion",
        params={"plataforma": "amazon_mx", "as_of": as_of_iso},
    )
    assert eva.status_code == 200, eva.text
    assert eva.json()["as_of"] == as_of_iso
    hoy = reloj_eva.date()
    hasta = hoy - dt.timedelta(days=1)
    desde = hasta - dt.timedelta(days=30)
    assert eva.json()["ventana_ads"] == {
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
    }
    assert llamadas == [corte_catalogo, corte_catalogo]


def test_get_estimacion_decimal_como_cadena_y_null_se_queda_null(escenario, monkeypatch):
    cliente, conn, _, _, ids = escenario
    lid = _listing_mx(conn, ids[0])
    lid_sin = _listing_mx(conn, ids[1])

    def fake_leer(_conn, listing_ids, *, as_of):
        return {lid: _margen(lid)} if lid in listing_ids else {}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)
    data = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx").json()
    por_id = {p["id"]: p["estimacion"] for prod in data["productos"] for p in prod["publicaciones"]}
    assert por_id[lid]["contribucion"] == "42.5000"
    assert isinstance(por_id[lid]["contribucion"], str)
    assert por_id[lid_sin]["contribucion"] is None
    assert por_id[lid_sin]["estado"] == "incompleta"
    assert por_id[lid_sin]["motivos"] == ["escenario_ausente"]


def test_get_estimacion_no_llama_http_oauth_ni_write(escenario, monkeypatch):
    cliente, _, _, fw, _ = escenario

    def prohibido(*args, **kwargs):
        raise AssertionError("GET no debe llamar red ni escritura")

    monkeypatch.setattr(fw.fm, "mutar", prohibido)
    monkeypatch.setattr("app.estimacion_repository.persistir_escenario", prohibido)
    monkeypatch.setattr("app.estimacion_fees.ProductFeesClient", prohibido)
    cat = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx")
    eva = cliente.get("/api/fabrica/evaluacion?plataforma=amazon_mx")
    assert cat.status_code == eva.status_code == 200
    assert "estimacion" in cat.json()["productos"][0]["publicaciones"][0]
    assert "estimacion" in eva.json()["publicaciones"][0]


def test_get_estimacion_leer_margenes_una_vez_por_request(escenario, monkeypatch):
    cliente, _, _, _, _ = escenario
    llamadas = []

    def fake_leer(_conn, listing_ids, *, as_of):
        llamadas.append(list(listing_ids))
        return {}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)
    cat = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx")
    eva = cliente.get("/api/fabrica/evaluacion?plataforma=amazon_mx")
    assert cat.status_code == eva.status_code == 200
    assert len(llamadas) == 2
    assert len(llamadas[0]) >= 1
    assert len(llamadas[1]) >= 1


def test_catalogo_estimacion_stub_sin_fila(escenario):
    cliente, _, _, _, _ = escenario
    data = cliente.get("/api/fabrica/catalogo?plataforma=amazon_mx").json()
    for prod in data["productos"]:
        for pub in prod["publicaciones"]:
            est = pub["estimacion"]
            assert est["estado"] == "incompleta"
            assert est["motivos"] == ["escenario_ausente"]
            assert est["snapshot_id"] is None
            assert est["contribucion"] is None
            assert est["base_porcentaje"] == "ingreso_normalizado"


# ---------------------------------------------------------------------------
# A7 B8: manual no-finito con mensaje que dice "no es finito"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "valor",
    ["NaN", "nan", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf")],
)
def test_objetivo_manual_no_finito_dice_no_es_finito(valor):
    """A7 B8: str y float no-finitos caen con el MISMO mensaje (los floats
    son el delta: en trunk daban el generico de Pydantic)."""
    from pydantic import ValidationError

    api_fabrica, _ = _modulos()
    with pytest.raises(ValidationError) as exc:
        api_fabrica.ObjetivoPlan(origen="manual_lanzamiento", acos_pct=valor)
    assert "no es finito" in str(exc.value)


@pytest.mark.parametrize("valor", ["20.5", 20.5, 20])
def test_objetivo_manual_finito_pasa_en_str_y_float(valor):
    """A7 B8: el finito pasa en ambas formas (el float finito aguas abajo
    se valida via str en _decimal, sin expansion binaria)."""
    api_fabrica, _ = _modulos()
    objetivo = api_fabrica.ObjetivoPlan(origen="manual_lanzamiento", acos_pct=valor)
    assert objetivo.acos_pct == valor


def test_objetivo_manual_exige_acos_pct_y_decimal():
    """A7 B8: None exige acos_pct; texto no numerico no es decimal."""
    from pydantic import ValidationError

    api_fabrica, _ = _modulos()
    with pytest.raises(ValidationError) as exc:
        api_fabrica.ObjetivoPlan(origen="manual_lanzamiento", acos_pct=None)
    assert "exige acos_pct" in str(exc.value)
    with pytest.raises(ValidationError) as exc:
        api_fabrica.ObjetivoPlan(origen="manual_lanzamiento", acos_pct="abc")
    assert "no es decimal" in str(exc.value)
    medido = api_fabrica.ObjetivoPlan(origen="margen_medido", acos_pct=None)
    assert medido.acos_pct is None


@pytest.mark.parametrize("valor", [float("nan"), float("inf")])
def test_crear_manual_no_finito_422_sin_filas(escenario, valor):
    """A7 B8: POST crear con NaN/Infinity JSON numerico -> 422 y 0 filas
    (el status ya pasaba en trunk; el MENSAJE del modelo discrimina)."""
    cliente, conn, solicitud, _, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    v2 = _solicitud_v2(
        solicitud, [listing], objetivo={"origen": "manual_lanzamiento", "acos_pct": valor}
    )
    # TestClient serializa con allow_nan=False: el NaN/Infinity del form roto
    # viaja como cuerpo crudo (el servidor lo parsea con json.loads).
    cuerpo = json.dumps({"solicitud": v2, "huella": "0" * 64, "confirmacion": "CREAR 5 CAMPAÑAS"})
    respuesta = cliente.post(
        "/api/fabrica/crear",
        headers={**HEADERS, "Content-Type": "application/json"},
        content=cuerpo,
    )
    assert respuesta.status_code == 422
    assert "no es finito" in respuesta.text  # discrimina: en trunk era "valid string"
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_crear_error_ajeno_sigue_generico_sin_input(escenario):
    """A7 B8: el passthrough del "no es finito" no abre la puerta: otros
    errores de validacion siguen con el generico y sin input crudo."""
    cliente, conn, solicitud, _, _ids = escenario
    v2 = _solicitud_v2(solicitud, [], objetivo={"origen": "margen_medido"})
    respuesta = cliente.post(
        "/api/fabrica/crear",
        headers=HEADERS,
        json={"solicitud": v2, "huella": "0" * 64, "confirmacion": "CREAR 5 CAMPAÑAS"},
    )
    assert respuesta.status_code == 422
    assert "Revisa" in respuesta.text
    assert "margen_medido" not in respuesta.text


# ---------------------------------------------------------------------------
# A7 B5: procedencia del target a 2 decimales (post-huella, fabrica.js intacto)
# ---------------------------------------------------------------------------


def test_procedencia_dos_dec_fija_los_3_formatos():
    """A7 B5: pura sobre crudos REALES de target_del_grupo: medida larga,
    clamp (el "[10, 45]" sin punto queda intacto, igual que enteros) y
    manual (sin numeros, intacta)."""
    from decimal import Decimal

    _, fw = _modulos()
    crudo = fp.target_del_grupo([Decimal("38.21")], Decimal("0.5")).procedencia
    assert crudo == "margen_minimo_grupo: 0.5 x 38.21 = 19.105 -> redondeo NUMERIC(6,2) = 19.10"
    assert fw._procedencia_dos_dec(crudo) == (
        "margen_minimo_grupo: 0.50 x 38.21 = 19.10 -> redondeo NUMERIC(6,2) = 19.10"
    )
    clamp = fp.target_del_grupo([Decimal("5")], Decimal("0.5")).procedencia
    assert clamp == "margen_minimo_grupo: 0.5 x 5 = 2.5 -> clamp [10, 45] = 10"
    assert (
        fw._procedencia_dos_dec(clamp)
        == "margen_minimo_grupo: 0.50 x 5 = 2.50 -> clamp [10, 45] = 10"
    )
    assert (
        fw._procedencia_dos_dec("manual_lanzamiento confirmado") == "manual_lanzamiento confirmado"
    )


def test_preview_formatea_procedencia_y_huella_sigue_valida(escenario, monkeypatch):
    """A7 B5: el preview publica la procedencia a 2 decimales y la huella
    sigue valida para crear (formato post-huella sobre la copia serializada:
    huella-neutral por construccion)."""
    import re

    cliente, conn, solicitud, fw, ids = escenario
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    v2 = _solicitud_v2(solicitud, [listing], objetivo={"origen": "margen_medido"})
    vista = _preview(cliente, v2)
    proc = vista["plan"]["objetivo"]["procedencia"]
    assert proc == "margen_minimo_grupo: 0.50 x 40.00 = 20.00"
    for token in re.findall(r"\d+\.\d+", proc):
        assert re.fullmatch(r"\d+\.\d{2}", token), token
    llamadas = _motor_simulado(monkeypatch, fw, conn)
    respuesta = _crear(cliente, v2, vista["huella"])
    assert respuesta.status_code == 200, respuesta.text
    assert llamadas == [vista["lote"]]


# ---------------------------------------------------------------------------
# JEV 2.2: export del preview (plan + huella + fuentes de semillas) y
# asesoria visible por huella (lectura pura; la biblioteca queda intacta)
# ---------------------------------------------------------------------------


def _ficha_jev_fabrica(conn, producto: int, listing: int) -> object:
    import uuid as _uuid

    ficha_id = _uuid.uuid4()
    conn.execute(
        "INSERT INTO jev_ficha_version (id, producto_id, plataforma, listings,"
        " hechos, desconocidos, sha256, aprobador, observado_at, revisar_antes_de)"
        " VALUES (%s, %s, 'amazon_mx', ARRAY[%s], %s::jsonb, '{}', %s, 'aprobador',"
        " now(), now() + interval '120 days')",
        (
            ficha_id,
            producto,
            listing,
            json.dumps([{"texto": "hecho", "fuente": "fuente"}]),
            "f" * 64,
        ),
    )
    return ficha_id


def _censo_fabrica(conn, producto: int):
    from datetime import UTC, datetime

    from app.jev_ads import CensoCongelado, EstadoAnuncio, MiembroCenso

    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'",
        (producto,),
    ).fetchone()[0]
    ficha_id = _ficha_jev_fabrica(conn, producto, listing)
    miembro = MiembroCenso(
        anuncio_ids=(listing,),
        producto_id=producto,
        listing_ids=frozenset({listing}),
        estados=(EstadoAnuncio("ENABLED", datetime.now(UTC)),),
        ficha_version_id=ficha_id,
    )
    return CensoCongelado(miembros=(miembro,), exhaustivo=True), ficha_id


def test_export_semillas_trae_plan_huella_y_fuentes_sin_tocar_biblioteca(escenario):
    """DoD 2.2: el export contiene plan, huella y filas fuente de semillas
    (biblioteca heredada incluida); exportar no crea ni elimina keywords ni
    modifica la biblioteca."""
    cliente, conn, solicitud, fw, ids = escenario
    conn.execute(
        "INSERT INTO negative_biblioteca(tipo_producto, platform, texto, origen)"
        " VALUES ('collar_perro', 'amazon_mx', 'antipulgas', 'manual')"
    )
    conteos_antes = {
        tabla: conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]
        for tabla in ("keyword_biblioteca", "negative_biblioteca")
    }
    export = cliente.post("/api/fabrica/export-semillas", json=solicitud)
    assert export.status_code == 200, export.text
    datos = export.json()
    preview = _preview(cliente, solicitud)
    assert datos["huella"] == preview["huella"]
    assert datos["plan_sha256"] == datos["huella"]
    assert datos["plan_canonico"] == preview["plan"]
    assert datos["fuentes_semillas"]["keywords_biblioteca"] == ["collar"]
    # G4-4: todas las fuentes, no solo la biblioteca de keywords.
    assert datos["fuentes_semillas"]["negativos_biblioteca"] == ["antipulgas"]
    assert isinstance(datos["fuentes_semillas"]["terminos_vendedores"], list)
    assert isinstance(datos["fuentes_semillas"]["terminos_exactos"], list)
    assert set(datos["terminos_a_cotejar"]) == {"collar", "antipulgas"}
    # G4-6 (R2): el rol de cada termino viaja con el; y los listings del plan.
    assert datos["roles_terminos"] == {"antipulgas": ["negativo"], "collar": ["keyword"]}
    assert datos["listings"] == sorted(
        fila[0]
        for fila in conn.execute(
            "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
        ).fetchall()
    )
    assert datos["plataforma"] == "amazon_mx"
    assert datos["productos"] == [ids[0]]
    assert (
        conn.execute(
            "SELECT count(*) FROM jev_revision WHERE plan_sha256 = %s",
            (datos["huella"],),
        ).fetchone()[0]
        == 0
    )
    assert {
        tabla: conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]
        for tabla in ("keyword_biblioteca", "negative_biblioteca")
    } == conteos_antes


def test_asesoria_por_huella_cambia_con_el_plan_y_conserva_fuentes(escenario):
    """DoD 2.2: el negativo heredado se coteja con los productos NUEVOS; la
    misma huella conserva las fuentes congeladas; cambiar parametros cambia
    la huella y la revision visible; el GET no escribe."""
    import uuid as _uuid

    from app.jev_ads import SemillasARevisar
    from app.jev_asesor import AsesorAds

    cliente, conn, solicitud, fw, ids = escenario
    conn.execute(
        "INSERT INTO negative_biblioteca(tipo_producto, platform, texto, origen)"
        " VALUES ('collar_perro', 'amazon_mx', 'antipulgas', 'manual')"
    )
    export = cliente.post("/api/fabrica/export-semillas", json=solicitud).json()
    censo, ficha_id = _censo_fabrica(conn, ids[0])

    def pedir_satisface(termino, ficha):
        import uuid as _uuid2
        from decimal import Decimal

        from app.jev_ads import ClavePar, Juicio
        from app.jev_juicios import ResultadoPar

        return ResultadoPar(
            juicio=Juicio(
                intento_id=_uuid2.uuid4(),
                clave=ClavePar("a" * 64, ficha.id, "b" * 64),
                relacion="satisface",
                probabilidades={
                    "satisface": Decimal("0.70"),
                    "no_satisface": Decimal("0.20"),
                    "informacion_insuficiente": Decimal("0.10"),
                },
                confidence=Decimal("0.80"),
                observado_at=NOW_FABRICA,
            ),
            usage=None,
            duracion_ms=5,
        )

    asesor = AsesorAds(
        conn, pedir=pedir_satisface, api_key="k", presupuesto=5, ahora=lambda: NOW_FABRICA
    )
    revision = asesor.evaluar(
        SemillasARevisar(
            plan_sha256=export["plan_sha256"],
            plan_canonico=export["plan_canonico"],
            fuentes_semillas=export["fuentes_semillas"],
            terminos=tuple(export["terminos_a_cotejar"]),
            censo=censo,
            plataforma="amazon_mx",
        ),
        solicitud_id=_uuid.uuid4(),
    )
    assert revision.presupuesto_agotado is False

    respuesta = cliente.get(f"/api/fabrica/asesoria/{export['huella']}")
    assert respuesta.status_code == 200, respuesta.text
    asesoria = respuesta.json()["asesoria"]
    assert asesoria["sujeto"] == "semillas"
    assert asesoria["plan_sha256"] == export["huella"]
    por_termino = {r["termino"]: r["resultado"] for r in asesoria["resultados"]}
    assert set(por_termino) == {"collar", "antipulgas"}
    assert por_termino["collar"]["tipo"] == "hay_compatible"
    assert asesoria["fuentes_semillas"] == export["fuentes_semillas"]

    # Repetir la misma huella conserva las fuentes congeladas (append-only:
    # una revision nueva con las MISMAS fuentes, la vieja intacta).
    conteo_revisiones = conn.execute(
        "SELECT count(*) FROM jev_revision WHERE plan_sha256 = %s",
        (export["huella"],),
    ).fetchone()[0]
    asesor.evaluar(
        SemillasARevisar(
            plan_sha256=export["plan_sha256"],
            plan_canonico=export["plan_canonico"],
            fuentes_semillas=export["fuentes_semillas"],
            terminos=tuple(export["terminos_a_cotejar"]),
            censo=censo,
            plataforma="amazon_mx",
        ),
        solicitud_id=_uuid.uuid4(),
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM jev_revision WHERE plan_sha256 = %s",
            (export["huella"],),
        ).fetchone()[0]
        == conteo_revisiones + 1
    )
    fuentes_guardadas = conn.execute(
        "SELECT fuentes_semillas FROM jev_revision WHERE plan_sha256 = %s"
        " ORDER BY created_at DESC LIMIT 1",
        (export["huella"],),
    ).fetchone()[0]
    assert fuentes_guardadas == export["fuentes_semillas"]

    # Cambiar un parametro cambia la huella: esa revision visible es OTRA
    # (404 hasta que alguien la revise).
    otra_solicitud = dict(solicitud)
    otra_solicitud["parametros"] = {
        rol: {"budget": "200.00", "bid": "4.00"} for rol in fp.ROLES_ORDEN_CREACION
    }
    export_2 = cliente.post("/api/fabrica/export-semillas", json=otra_solicitud).json()
    assert export_2["huella"] != export["huella"]
    assert cliente.get(f"/api/fabrica/asesoria/{export_2['huella']}").status_code == 404
    asesor.evaluar(
        SemillasARevisar(
            plan_sha256=export_2["plan_sha256"],
            plan_canonico=export_2["plan_canonico"],
            fuentes_semillas=export_2["fuentes_semillas"],
            terminos=tuple(export_2["terminos_a_cotejar"]),
            censo=censo,
            plataforma="amazon_mx",
        ),
        solicitud_id=_uuid.uuid4(),
    )
    respuesta_2 = cliente.get(f"/api/fabrica/asesoria/{export_2['huella']}")
    assert respuesta_2.status_code == 200
    assert respuesta_2.json()["asesoria"]["plan_sha256"] == export_2["huella"]

    # El GET no escribe: los conteos de revisiones/eventos no cambian.
    conteos = {
        tabla: conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]
        for tabla in ("jev_revision", "jev_par_evento")
    }
    cliente.get(f"/api/fabrica/asesoria/{export['huella']}")
    assert {
        tabla: conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]
        for tabla in ("jev_revision", "jev_par_evento")
    } == conteos


def _juicio_simple(termino, ficha, relacion="satisface"):
    import uuid as _uuid
    from decimal import Decimal

    from app.jev_ads import ClavePar, Juicio

    return Juicio(
        intento_id=_uuid.uuid4(),
        clave=ClavePar("a" * 64, ficha.id, "b" * 64),
        relacion=relacion,
        probabilidades={
            "satisface": Decimal("0.70"),
            "no_satisface": Decimal("0.20"),
            "informacion_insuficiente": Decimal("0.10"),
        },
        confidence=Decimal("0.80"),
        observado_at=NOW_FABRICA,
    )


NOW_FABRICA = dt.datetime(2026, 10, 4, tzinfo=dt.UTC)


def test_cli_evaluar_plan_calcula_el_export_y_la_asesoria_queda_por_huella(
    escenario, tmp_path, monkeypatch
):
    """R2 y bloqueante de codex en B10: el CLI no confia en un export editado.
    Recibe la MISMA solicitud del preview, calcula el export por el camino del
    endpoint y la asesoria queda en la huella del plan; una solicitud que no
    valida sale 2 sin escribir."""
    import functools
    import uuid as _uuid
    from decimal import Decimal

    import tools.jev_ads as tool_jev
    from app.jev_ads import ClavePar, Juicio
    from app.jev_asesor import AsesorAds
    from app.jev_juicios import ResultadoPar
    from tools.jev_ads import main as cli_jev

    cliente, conn, solicitud, fw, ids = escenario
    # captured_at con el reloj de la base: el trigger lo compara con clock_timestamp().
    monkeypatch.setattr(
        tool_jev, "AsesorAds", functools.partial(AsesorAds, ahora=lambda: ahora_db(conn))
    )
    listing = conn.execute(
        "SELECT id FROM listing WHERE product_id = %s AND platform = 'amazon_mx'", (ids[0],)
    ).fetchone()[0]
    _ficha_jev_fabrica(conn, ids[0], listing)
    export = cliente.post("/api/fabrica/export-semillas", json=solicitud).json()
    ruta = tmp_path / "solicitud.json"
    ruta.write_text(json.dumps(solicitud), encoding="utf-8")

    def pedir(termino, ficha):
        return ResultadoPar(
            juicio=Juicio(
                intento_id=_uuid.uuid4(),
                clave=ClavePar("a" * 64, ficha.id, "b" * 64),
                relacion="satisface",
                probabilidades={
                    "satisface": Decimal("0.80"),
                    "no_satisface": Decimal("0.10"),
                    "informacion_insuficiente": Decimal("0.10"),
                },
                confidence=Decimal("0.80"),
                observado_at=NOW_FABRICA,
            ),
            usage=None,
            duracion_ms=5,
        )

    argv = ["evaluar-plan", "--plan", str(ruta), "--solicitud", str(_uuid.uuid4())]
    salida: list[str] = []
    assert cli_jev(argv, pedir=pedir, imprimir=salida.append) == 0
    assert any("pares nuevos 1, reutilizables 0; pagaria 1" in linea for linea in salida), salida
    assert cli_jev([*argv, "--aplicar"], pedir=pedir, imprimir=salida.append) == 0
    esperado = f"resultado grupo collar (keyword) HayCompatible productos=[{ids[0]}] cobertura=1/1"
    assert esperado in salida
    asesoria = cliente.get(f"/api/fabrica/asesoria/{export['huella']}").json()["asesoria"]
    assert asesoria["plan_sha256"] == export["huella"]
    assert asesoria["fuentes_semillas"] == export["fuentes_semillas"]
    ruta.write_text(json.dumps({**solicitud, "modo": "otro"}), encoding="utf-8")
    revisiones = conn.execute("SELECT count(*) FROM jev_revision").fetchone()[0]
    assert cli_jev([*argv[:3], "--solicitud", str(_uuid.uuid4()), "--aplicar"], pedir=pedir) == 2
    assert conn.execute("SELECT count(*) FROM jev_revision").fetchone()[0] == revisiones
    # Bien formada pero el plan no se arma (listing que no existe): 2 tambien.
    ruta.write_text(json.dumps({**solicitud, "listing_ids": [999_999]}), encoding="utf-8")
    assert cli_jev([*argv[:3], "--solicitud", str(_uuid.uuid4()), "--aplicar"], pedir=pedir) == 2
    assert conn.execute("SELECT count(*) FROM jev_revision").fetchone()[0] == revisiones


# ---------------------------------------------------------------------------
# I.5: rutas del impulso y del retiro
# ---------------------------------------------------------------------------


def _db_i5(conn):
    from test_migracion_0064 import SQL64
    from test_migracion_0065 import SQL65
    from test_migracion_0066 import SQL66
    from test_migracion_0068 import SQL68
    from test_migracion_0069 import SQL69
    from test_retiro_anuncios import SQL78, SQL79, SQL_FRESCO

    conn.execute(SQL64)
    conn.execute(SQL65)
    conn.execute(SQL66)
    conn.execute(SQL68)
    conn.execute(SQL69)
    conn.execute(SQL78)
    conn.execute(SQL79)
    # VENTAS cierre 3: planea_retiro lee `ledger_fresco_at` de la vista real
    # (0118) y aqui la corrida deja una copia del libro fresca.
    conn.execute(SQL_FRESCO)
    marca_ledger_fresco(conn)


def _lid_de(conn, pid):
    return conn.execute(
        "SELECT id FROM listing WHERE product_id = %s ORDER BY id LIMIT 1", (pid,)
    ).fetchone()[0]


def _sugeridor_fijo_i5(monkeypatch):
    from decimal import Decimal

    from app import api_fabrica

    def fijo(plataforma, moneda):
        def sugiere(asins, expresiones_por_rol):
            return {
                rol: (Decimal("1.00") if exprs else None)
                for rol, exprs in expresiones_por_rol.items()
            }

        return sugiere

    monkeypatch.setattr(api_fabrica, "_sugeridor_plataforma", fijo)


def _ejecutor_siembra_i5(monkeypatch, conn):
    from app import api_fabrica
    from app import impulso_io as io

    def fabrica(una_conn, confirmacion):
        def ejecuta(plan_grupo, huella, lote):
            una_conn.execute(
                "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
                " go_literal, huella, plan, modo_goal, estado) VALUES (%s, 'amazon_mx',"
                " 'aros', 'Base', %s, %s, '{}'::jsonb, 'shadow', 'applied')",
                (lote, confirmacion, huella),
            )
            grupo = una_conn.execute(
                "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
                " target_acos_pct, target_derivado_pct, fraccion, target_procedencia,"
                " go_literal, tipo) VALUES ('amazon_mx', 'aros', 'Base', %s, 19.10,"
                " 19.1040, 0.5, 'm', 'go', 'impulso') RETURNING id",
                (lote,),
            ).fetchone()[0]
            return io.EjecucionFabrica(lote=lote, grupo_id=grupo, estado_lote="applied")

        return ejecuta

    monkeypatch.setattr(api_fabrica, "_ejecutor_lanzar", fabrica)


def test_i5_token_antes_de_conectar_admin(escenario, monkeypatch):
    """I.5: las cuatro rutas con token responden 401 sin el header y con
    el token en la query, sin abrir la conexion admin."""
    cliente, _, _, fw, _ = escenario

    def prohibido(*args, **kwargs):
        raise AssertionError("conexion antes de auth")

    monkeypatch.setattr(fw, "connect", prohibido)
    for path in (
        "impulso/lanzar",
        "impulso/1/pausar",
        "retiro/ejecutar",
        "retiro/reponer",
    ):
        r = cliente.post(f"/api/fabrica/{path}?x-orbit-token={TOKEN}", json={})
        assert r.status_code == 401, path
    r = cliente.post("/api/fabrica/impulso/lanzar", json={})
    assert r.status_code == 401


def test_i5_planes_200_sin_escribir(escenario, monkeypatch):
    """I.5: las dos rutas plan responden 200 y no escriben nada."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    antes = (
        conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0],
        conn.execute("SELECT count(*) FROM impulso").fetchone()[0],
        conn.execute("SELECT count(*) FROM anuncio_retiro").fetchone()[0],
    )
    r = cliente.post(
        "/api/fabrica/impulso/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "subfamilia_por_listing": {str(lid): "aros"},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["confirmacion_esperada"] == "LANZAR IMPULSO DE 1 PRODUCTO"
    r = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    )
    assert r.status_code == 200, r.text
    assert "huella" in r.json()
    assert (
        conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0],
        conn.execute("SELECT count(*) FROM impulso").fetchone()[0],
        conn.execute("SELECT count(*) FROM anuncio_retiro").fetchone()[0],
    ) == antes


def test_claridad_d_subfamilia_escrita_se_normaliza_y_avisa_si_es_nueva(escenario, monkeypatch):
    """CLARIDAD 01 D.4 (dinero): la subfamilia elige los negativos de la
    campana auto. "Arras para boda" daba 422; ahora el plan sale con
    arras_para_boda y avisa que es nueva (sin negativos). Con kit_arras
    en la biblioteca, no es nueva. Una conocida sin negativos tambien avisa."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    conn.execute(
        "INSERT INTO negative_biblioteca(tipo_producto, platform, texto, origen)"
        " VALUES ('kit_arras', 'amazon_mx', 'gratis', 'manual')"
    )

    def plan(subfamilia):
        r = cliente.post(
            "/api/fabrica/impulso/plan",
            json={
                "plataforma": "amazon_mx",
                "listing_ids": [lid],
                "subfamilia_por_listing": {str(lid): subfamilia},
            },
        )
        assert r.status_code == 200, r.text
        (p,) = r.json()["planes"]
        return p["subfamilia"], p["subfamilia_nueva"], p["sin_negativos"], p["negatives"]

    assert plan("Arras para boda") == ("arras_para_boda", True, True, [])
    assert plan("kit_arras") == ("kit_arras", False, False, ["gratis"])
    # collar_perro tiene keywords en la biblioteca pero ningun negativo:
    # no es nueva y aun asi la auto arranca sin negativos.
    assert plan("collar_perro") == ("collar_perro", False, True, [])


def test_i5_plan_tope_no_numerico_422(escenario, monkeypatch):
    """N1: tope_monto 'abc' da 422, no 500 (Decimal lanza
    InvalidOperation, no ValueError)."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    r = cliente.post(
        "/api/fabrica/impulso/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "subfamilia_por_listing": {str(lid): "aros"},
            "tope_monto": "abc",
        },
    )
    assert r.status_code == 422, r.text


def test_i5_plan_tope_fuera_de_rango_422(escenario, monkeypatch):
    """R09-r2 B-9: tope que redondea a cero o desborda money_amount
    (NUMERIC 14,4) da 422 en el contrato, no 500 en el INSERT."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    for tope in ("0.00001", "99999999999999"):
        r = cliente.post(
            "/api/fabrica/impulso/plan",
            json={
                "plataforma": "amazon_mx",
                "listing_ids": [lid],
                "subfamilia_por_listing": {str(lid): "aros"},
                "tope_monto": tope,
            },
        )
        assert r.status_code == 422, (tope, r.text)


def test_i5_lanzar_huella_vieja_409_con_vista_nueva(escenario, monkeypatch):
    """I.5: lanzar con huella vieja responde 409, el detalle trae la
    vista previa nueva y no crea ningun lote."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": "0" * 64,
            "confirmacion": "LANZAR IMPULSO DE 1 PRODUCTO",
            "actor": "dueno",
        },
    )
    assert r.status_code == 409, r.text
    detalle = r.json()["detail"]
    assert "vista_previa" in detalle
    assert detalle["vista_previa"]["confirmacion_esperada"] == "LANZAR IMPULSO DE 1 PRODUCTO"
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0


def test_i5_lanzar_200_y_pausar_404(escenario, monkeypatch):
    """I.5: lanzar cableado crea el impulso; pausar un impulso que no
    existe da 404."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["lanzados"]) == 1
    assert conn.execute("SELECT count(*) FROM impulso").fetchone()[0] == 1
    r = cliente.post(
        "/api/fabrica/impulso/999999/pausar",
        headers=HEADERS,
        json={"confirmacion": "PAUSAR IMPULSO"},
    )
    assert r.status_code == 404


def test_i5_literales_y_campo_extra_422(escenario, monkeypatch):
    """I.5: literal distinto (aunque solo cambie N) da 422; un campo
    extra da 422 sin repetir el valor recibido."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    lid_sin = _lid_de(conn, ids[1])
    _bolsa(conn, lid_sin, "ad-i5")
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    base = {"solicitud": sol, "huella": vista["huella"], "actor": "dueno"}
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={**base, "confirmacion": "LANZAR IMPULSO DE 2 PRODUCTOS"},
    )
    assert r.status_code == 422
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid_sin], "motivo": "sin_pedidos"},
    ).json()
    rej = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid_sin],
        "motivo": "sin_pedidos",
        "huella": plan["huella"],
        "actor": "dueno",
    }
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={**rej, "confirmacion": "SACAR 5 ANUNCIOS"},
    )
    assert r.status_code == 422, r.text
    escritor, _puts = _escritor(_fila("ad-i5", "ENABLED"))
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={**rej, "confirmacion": "SACAR 1 ANUNCIOS"},
    )
    assert r.status_code == 200, r.text
    (ret,) = conn.execute("SELECT id FROM anuncio_retiro").fetchall()
    r = cliente.post(
        "/api/fabrica/retiro/reponer",
        headers=HEADERS,
        json={"retiro_ids": [ret[0]], "confirmacion": "REGRESAR 2 ANUNCIOS", "actor": "dueno"},
    )
    assert r.status_code == 422
    r = cliente.post(
        "/api/fabrica/retiro/reponer",
        headers=HEADERS,
        json={
            "retiro_ids": [ret[0]],
            "confirmacion": "REGRESAR 1 ANUNCIOS",
            "actor": "dueno",
            "token": "SECRETO-NO-REPETIBLE",
        },
    )
    assert r.status_code == 422
    assert "SECRETO-NO-REPETIBLE" not in r.text


def test_r09r4_ap04_ejecutar_con_lote_propio_200(escenario, monkeypatch):
    """R09-r4 B6 (AP04): ejecutar valida el lote contra los listings
    pedidos (no contra lista vacia): lote propio pasa."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[0])
    _bolsa(conn, lid, "ad-ap04")
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado) VALUES ('grupo-ap04', 'amazon_mx', 'aros', 'B5',"
        " 'go', 'h', '{}'::jsonb, 'shadow', 'applied')"
    )
    gid = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal,"
        " tipo) VALUES ('amazon_mx', 'aros', 'B5', 'grupo-ap04', 19.10, 19.1040, 0.5, 'm',"
        " 'go', 'fabrica5') RETURNING id"
    ).fetchone()[0]
    from test_fabrica_migracion import _entidad

    camp = _entidad(conn, "amazon_mx", "campaign", "c-ap04")
    ag5 = _entidad(conn, "amazon_mx", "ad_group", "ag-ap04", parent=camp)
    conn.execute(
        "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
        " VALUES (%s, 'category_exact', %s, %s)",
        (gid, camp, ag5),
    )
    _entidad(conn, "amazon_mx", "product_ad", "ad-5ap04", parent=ag5, listing_id=lid)
    conn.commit()
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "subfamilia",
            "lote": "grupo-ap04",
        },
    ).json()
    escritor, _puts = _escritor(_fila("ad-ap04", "ENABLED"))
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "subfamilia",
            "lote": "grupo-ap04",
            "huella": plan["huella"],
            "confirmacion": f"SACAR {len(plan['anuncios'])} ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text


def test_r09r4_ap06_reponer_parcial_dice_cada_anuncio(escenario, monkeypatch):
    """R09-r4 B6 (AP06) + AUTO-03 G.4: regreso parcial (uno falla): 200
    con 1 de 2 y el resultado de cada anuncio, el fallido con su
    detalle; nunca 500 pelado."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-ok6")
    _bolsa(conn, lid, "ad-bad6", ag="ag-b6", camp="c-b6")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    escritor, _puts = _escritor({**_fila("ad-ok6", "ENABLED"), **_fila("ad-bad6", "ENABLED")})
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": f"SACAR {len(plan['anuncios'])} ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    rids = r.json()["retiro_ids"]
    escritor2, _puts2 = _escritor(
        {**_fila("ad-ok6", "PAUSED"), **_fila("ad-bad6", "PAUSED")},
        rechaza_put=frozenset({"ad-bad6"}),
    )
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor2)
    r = cliente.post(
        "/api/fabrica/retiro/reponer",
        headers=HEADERS,
        json={"retiro_ids": rids, "confirmacion": "REGRESAR 2 ANUNCIOS", "actor": "dueno"},
    )
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert (cuerpo["repuestos"], cuerpo["total"]) == (1, 2)
    por_anuncio = {a["ad_id_externo"]: a["resultado"] for a in cuerpo["anuncios"]}
    assert por_anuncio == {"ad-ok6": "repuesto", "ad-bad6": "fallo"}
    assert cuerpo["adoptados"] == [] and cuerpo["requieren_recreacion"] == []


def test_r09r4_ap08_ids_solo_abiertos(escenario, monkeypatch):
    """R09-r4 B6 (AP08): retiro_ids de la respuesta trae solo abiertos
    del lote (no los ya regresados)."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-ok8")
    _bolsa(conn, lid, "ad-8b", ag="ag-8b", camp="c-8b")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    escritor, _puts = _escritor({**_fila("ad-ok8", "ENABLED"), **_fila("ad-8b", "ENABLED")})
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    cuerpo = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "motivo": "sin_pedidos",
        "huella": plan["huella"],
        "confirmacion": f"SACAR {len(plan['anuncios'])} ANUNCIOS",
        "actor": "dueno",
    }
    r = cliente.post("/api/fabrica/retiro/ejecutar", headers=HEADERS, json=cuerpo)
    assert r.status_code == 200, r.text
    primero, segundo = r.json()["retiro_ids"]
    r = cliente.post(
        "/api/fabrica/retiro/reponer",
        headers=HEADERS,
        json={"retiro_ids": [primero], "confirmacion": "REGRESAR 1 ANUNCIOS", "actor": "dueno"},
    )
    assert r.status_code == 200, r.text
    r = cliente.post("/api/fabrica/retiro/ejecutar", headers=HEADERS, json=cuerpo)
    assert r.status_code == 200, r.text
    # El repuesto se retira de nuevo (nuevo rid); los ids traen solo
    # abiertos del lote, nunca el ya regresado.
    assert primero not in r.json()["retiro_ids"]
    assert segundo in r.json()["retiro_ids"]


def test_r09r4_ap12_impulso_lote_sin_impulso_404(escenario):
    """R09-r4 B6 (AP12): motivo 'impulso' con lote que no tiene
    impulso: 404, no pasa con impulso None."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[0])
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado) VALUES ('grupo-a12', 'amazon_mx', 'aros', 'B5',"
        " 'go', 'h', '{}'::jsonb, 'shadow', 'applied')"
    )
    conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal,"
        " tipo) VALUES ('amazon_mx', 'aros', 'B5', 'grupo-a12', 19.10, 19.1040, 0.5, 'm',"
        " 'go', 'fabrica5')"
    )
    conn.commit()
    r = cliente.post(
        "/api/fabrica/retiro/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "impulso",
            "lote": "grupo-a12",
        },
    )
    assert r.status_code == 404, r.text


def test_i5_ejecutar_parcial_dice_cada_anuncio(escenario, monkeypatch):
    """R09-r2 B-7 + AUTO-03 G.4: con un anuncio no confirmable, ejecutar
    registra el bueno y responde 1 de 2 nombrando al otro con su
    resultado (no 500 pelado)."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-ok")
    _bolsa(conn, lid, "ad-bad", ag="ag-bad", camp="c-bad")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    escritor, _puts = _escritor({**_fila("ad-ok", "ENABLED"), **_fila("ad-bad", "ARCHIVED")})
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": "SACAR 2 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert (cuerpo["retirados"], cuerpo["total"]) == (1, 2)
    assert [(a["ad_id_externo"], a["resultado"]) for a in cuerpo["anuncios"]] == [
        ("ad-bad", "archivado"),
        ("ad-ok", "retirado"),
    ]
    assert len(cuerpo["retiro_ids"]) == 1
    assert conn.execute("SELECT ad_id_externo FROM anuncio_retiro").fetchall() == [("ad-ok",)]


def test_i5_reponer_multiplataforma_422_sin_tocar_amazon(escenario, monkeypatch):
    """R09-r2 A-9: reponer retiros de MX+US da 422 antes de preparar
    ningun escritor (uno por plataforma)."""
    from test_fabrica_migracion import _entidad

    from app.ads import archivar

    cliente, conn, _, _, _ids = escenario
    _db_i5(conn)
    rids = []
    for plat, ad in (("amazon_mx", "ad-mx"), ("amazon_us", "ad-us")):
        ent = _entidad(conn, plat, "product_ad", ad)
        rids.append(
            conn.execute(
                "INSERT INTO anuncio_retiro (platform, motivo, modo, lote_retiro,"
                " ad_entity_id, ad_id_externo, ad_group_externo, campana_externa, sku,"
                " asin, reversa, retirado_el, actor) VALUES (%s, 'sin_pedidos', 'pausa',"
                " 'lot', %s, %s, 'ag', 'camp', 'sku', 'asin', '{}', now(), 'dueno')"
                " RETURNING id",
                (plat, ent, ad),
            ).fetchone()[0]
        )
    conn.commit()

    def _no_debe_llamarse(platform, **_kw):
        raise AssertionError("no debe preparar escritor con mezcla")

    monkeypatch.setattr(archivar, "preparar_escritor", _no_debe_llamarse)
    r = cliente.post(
        "/api/fabrica/retiro/reponer",
        headers=HEADERS,
        json={"retiro_ids": rids, "confirmacion": "REGRESAR 2 ANUNCIOS", "actor": "dueno"},
    )
    assert r.status_code == 422, r.text


def test_i5_lanzar_actor_con_nul_422_sin_mutar(escenario, monkeypatch):
    """R09 B2 (v11): actor con NUL se rechaza con 422 ANTES de crear
    campanas: la fabrica no corre y no queda lote."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "due\x00no",
        },
    )
    assert r.status_code == 422, r.text
    assert conn.execute("SELECT count(*) FROM fabrica_lote").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM impulso").fetchone()[0] == 0


def test_i5_ejecutar_sin_sku_422_sin_put(escenario, monkeypatch):
    """R09 B5 (h): ejecutar con anuncio sin sku (seller_sku NULL): 422
    antes del primer PUT, sin filas."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-h")
    conn.execute("UPDATE listing SET seller_sku = NULL WHERE id = %s", (lid,))
    conn.commit()
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    escritor, puts = _escritor(_fila("ad-h", "ENABLED"))
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 422, r.text
    assert puts == []
    assert conn.execute("SELECT count(*) FROM anuncio_retiro").fetchone()[0] == 0


def _plan_retiro(cliente, plataforma, lids, motivo, lote=None):
    cuerpo = {"plataforma": plataforma, "listing_ids": lids, "motivo": motivo}
    if lote is not None:
        cuerpo["lote"] = lote
    return cliente.post("/api/fabrica/retiro/plan", json=cuerpo)


def test_i5_retiro_impulso_sin_impresiones_422(escenario):
    """R09 B7 (a): motivo 'impulso' sin una lectura con impresiones: 422;
    con impresiones, el plan trae la bolsa."""
    from test_impulso_io import _impulso_vivo
    from test_retiro_anuncios import _bolsa

    _cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[0])
    _bolsa(conn, lid, "ad-bolsa")
    imp = _impulso_vivo(conn, pid=ids[0], lid=lid, lote="impulso-b7a")
    r = _plan_retiro(_cliente, "amazon_mx", [lid], "impulso", lote="impulso-b7a")
    assert r.status_code == 422, r.text
    conn.execute(
        "INSERT INTO impulso_lectura (impulso_id, corte, leido_el, dias_observados,"
        " impresiones, clics, gasto, gasto_moneda, pedidos, veredicto, es_final, hecho)"
        " VALUES (%s, CURRENT_DATE, now(), 1, 100, 1, 10, 'MXN', 0, 'en_curso', false, 'nada')",
        (imp["impulso"],),
    )
    conn.commit()
    r = _plan_retiro(_cliente, "amazon_mx", [lid], "impulso", lote="impulso-b7a")
    assert r.status_code == 200, r.text
    assert [a["ad_id_externo"] for a in r.json()["anuncios"]] == ["ad-bolsa"]


def test_i5_retiro_sin_pedidos_conserva_impulso_vivo(escenario, monkeypatch):
    """R09 B7 (b): 'sin_pedidos' sin lote no trae ni retira los anuncios
    del impulso vivo."""
    from test_fabrica_migracion import _entidad
    from test_impulso_io import _impulso_vivo
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-bolsa")
    imp = _impulso_vivo(conn, pid=ids[1], lid=lid, lote="impulso-b7b")
    ag = conn.execute(
        "SELECT ad_group_ad_entity_id FROM campana_grupo_rol WHERE grupo_id = %s LIMIT 1",
        (imp["grupo"],),
    ).fetchone()[0]
    pa = _entidad(conn, "amazon_mx", "product_ad", "ad-imp", parent=ag, listing_id=lid)
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
        " VALUES (%s, 'ENABLED', now())",
        (pa,),
    )
    conn.commit()
    r = _plan_retiro(cliente, "amazon_mx", [lid], "sin_pedidos")
    assert r.status_code == 200, r.text
    assert [a["ad_id_externo"] for a in r.json()["anuncios"]] == ["ad-bolsa"]
    escritor, puts = _escritor({**_fila("ad-bolsa", "ENABLED"), **_fila("ad-imp", "ENABLED")})
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    p = r.json()
    r2 = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": p["huella"],
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r2.status_code == 200, r2.text
    assert puts == [("ad-bolsa", "PAUSED")]


def test_i5_retiro_subfamilia_exige_lote_propio(escenario):
    """R09 B7 (c/d): 'subfamilia' sin lote 422; con lote ajeno (grupo con
    ads de otro listing) 422; con lote propio protege al grupo nuevo."""
    from test_fabrica_migracion import _entidad, _producto
    from test_impulso_io import _impulso_vivo
    from test_retiro_anuncios import _bolsa

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[0])
    _bolsa(conn, lid, "ad-bolsa")
    r = _plan_retiro(cliente, "amazon_mx", [lid], "subfamilia")
    assert r.status_code == 422, r.text
    pid2, lid2 = _producto(conn, sku="SS-X", asin="B0XXXXXXXX", seller_sku="SS-X")
    ajeno = _impulso_vivo(conn, pid=pid2, lid=lid2, lote="lote-ajeno")
    ag2 = conn.execute(
        "SELECT ad_group_ad_entity_id FROM campana_grupo_rol WHERE grupo_id = %s LIMIT 1",
        (ajeno["grupo"],),
    ).fetchone()[0]
    pa2 = _entidad(conn, "amazon_mx", "product_ad", "ad-ajeno", parent=ag2, listing_id=lid2)
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
        " VALUES (%s, 'ENABLED', now())",
        (pa2,),
    )
    conn.commit()
    r = _plan_retiro(cliente, "amazon_mx", [lid], "subfamilia", lote="lote-ajeno")
    assert r.status_code == 422, r.text
    # Lote propio (grupo fabrica5 con un ad del listing): 200 y protege.
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado) VALUES ('grupo-5', 'amazon_mx', 'aros', 'B5',"
        " 'go', 'h', '{}'::jsonb, 'shadow', 'applied')"
    )
    gid = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal,"
        " tipo) VALUES ('amazon_mx', 'aros', 'B5', 'grupo-5', 19.10, 19.1040, 0.5, 'm',"
        " 'go', 'fabrica5') RETURNING id"
    ).fetchone()[0]
    camp = _entidad(conn, "amazon_mx", "campaign", "c-5")
    ag5 = _entidad(conn, "amazon_mx", "ad_group", "ag-5", parent=camp)
    conn.execute(
        "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
        " VALUES (%s, 'category_exact', %s, %s)",
        (gid, camp, ag5),
    )
    pa5 = _entidad(conn, "amazon_mx", "product_ad", "ad-5", parent=ag5, listing_id=lid)
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
        " VALUES (%s, 'ENABLED', now())",
        (pa5,),
    )
    conn.commit()
    r = _plan_retiro(cliente, "amazon_mx", [lid], "subfamilia", lote="grupo-5")
    assert r.status_code == 200, r.text
    assert [a["ad_id_externo"] for a in r.json()["anuncios"]] == ["ad-bolsa"]


def test_i5_ejecutar_devuelve_retiro_ids(escenario, monkeypatch):
    """R09 B8 (p2): ejecutar trae los ids abiertos del lote."""
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-a")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    escritor, _puts = _escritor(_fila("ad-a", "ENABLED"))
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor)
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    rid = conn.execute("SELECT id FROM anuncio_retiro").fetchone()[0]
    assert r.json()["retiro_ids"] == [rid]


def test_i5_ejecutar_huella_vieja_409(escenario, monkeypatch):
    """R09 B12 (R7): ejecutar el retiro con una huella vieja da 409."""
    from test_retiro_anuncios import _bolsa

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-a")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    assert plan["huella"] != "0" * 64
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": "0" * 64,
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 409, r.text
    assert conn.execute("SELECT count(*) FROM anuncio_retiro").fetchone()[0] == 0


def test_i5_lanzar_con_ejecutor_real_200(escenario, monkeypatch):
    """R09 B12 (R5): lanzar con el ejecutor REAL crea las 2 campanas en
    Amazon (falso) y el impulso; con esperado=5 abortaria todo."""

    import httpx
    import psycopg
    from test_fabrica_campanas import _CREDS, _Amazon, _ClienteLectura, _perfil

    from app import fabrica_motor as fm
    from app import fabrica_registro as fr
    from app.ads.config import AdsCredentials
    from app.ads.write import AdsWriteClient

    class _AmazonPausado(_Amazon):
        def __call__(self, request):
            if request.method == "PUT" and str(request.url).endswith("/sp/campaigns"):
                cuerpo = json.loads(request.content)
                for c in cuerpo["campaigns"]:
                    self.objetos[str(c["campaignId"])]["state"] = str(c["state"])
                return httpx.Response(207, json={"campaigns": {"success": [], "error": []}})
            return super().__call__(request)

        def _list(self, path, body):
            import app.fabrica_plan as fp

            filtro = fp.FILTRO_ID_POR_LIST[path]
            ext = body[filtro]["include"][0]
            contenedor = fp.CONTENEDOR_POR_LIST[path]
            clave = fp.CLAVE_ID_POR_PATH[path.removesuffix("/list")]
            estado = self.objetos.get(ext, {}).get("state", "ENABLED")
            return httpx.Response(
                200, json={contenedor: [{**self.objetos.get(ext, {}), clave: ext, "state": estado}]}
            )

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    amazon = _AmazonPausado()
    transporte = httpx.MockTransport(amazon)
    monkeypatch.setattr(
        AdsCredentials, "from_secrets_dir", classmethod(lambda cls, *a, **k: _CREDS)
    )
    monkeypatch.setattr(fm, "AdsClient", lambda cred: _ClienteLectura(transporte))
    monkeypatch.setattr(fm, "evaluar_perfiles", lambda c: [_perfil()])
    monkeypatch.setattr(
        fm,
        "AdsWriteClient",
        lambda *a, **kw: AdsWriteClient(*a, **{**kw, "transport": transporte}),
    )
    monkeypatch.setattr(fm.time, "sleep", lambda s: None)
    dsn = _test_dsn()
    dbname = conn.info.dbname
    monkeypatch.setattr(fm, "connect", lambda d: psycopg.connect(dsn, dbname=dbname))

    def _sync(cliente_lectura):
        propia = psycopg.connect(dsn, dbname=dbname, autocommit=True)
        try:
            camps = {}
            for ext in amazon.objetos:
                base, num = ext.rsplit("-", 1)
                if base == "campaigns":
                    camps[num] = propia.execute(
                        "INSERT INTO ad_entity (platform, kind, external_id) VALUES"
                        " ('amazon_mx', 'campaign', %s) ON CONFLICT DO NOTHING RETURNING id",
                        (ext,),
                    ).fetchone()[0]
            for ext in amazon.objetos:
                base, num = ext.rsplit("-", 1)
                if base == "adGroups":
                    propia.execute(
                        "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
                        " VALUES ('amazon_mx', 'ad_group', %s, %s) ON CONFLICT DO NOTHING",
                        (ext, camps[num]),
                    )
        finally:
            propia.close()

    monkeypatch.setattr(fr, "_sync", _sync)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["lanzados"]) == 1
    assert conn.execute("SELECT count(*) FROM impulso").fetchone()[0] == 1
    assert amazon.creados.get("/sp/campaigns") == 2
    assert (
        conn.execute(
            "SELECT estado FROM fabrica_lote WHERE lote = %s",
            (r.json()["lanzados"][0]["lote"],),
        ).fetchone()[0]
        == "applied"
    )


def test_i5_plan_listing_inexistente_no_lanzable(escenario, monkeypatch):
    """No-bloq 3 (v5): un listing inexistente sale como no lanzable, no 500."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    r = cliente.post(
        "/api/fabrica/impulso/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid, 999999],
            "subfamilia_por_listing": {str(lid): "aros", "999999": "aros"},
        },
    )
    assert r.status_code == 200, r.text
    assert [p["listing_id"] for p in r.json()["planes"]] == [lid]
    assert [n["listing_id"] for n in r.json()["no_lanzables"]] == [999999]


def test_i5_plan_listing_otro_mercado_no_lanzable(escenario, monkeypatch):
    """No-bloq 3 (v6): un listing MX pedido como US sale no lanzable, no 500."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    r = cliente.post(
        "/api/fabrica/impulso/plan",
        json={
            "plataforma": "amazon_us",
            "listing_ids": [lid],
            "subfamilia_por_listing": {str(lid): "aros"},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["planes"] == []
    assert [n["listing_id"] for n in r.json()["no_lanzables"]] == [lid]


def test_i5_plan_sin_sku_no_tumba_a_los_demas(escenario, monkeypatch):
    """No-bloq 3 (v7): una publicacion sin seller_sku no tumba la vista."""
    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    lid = _lid_de(conn, ids[0])
    sin_sku = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', 'B0SYNSINSK', NULL) RETURNING id",
        (ids[0],),
    ).fetchone()[0]
    r = cliente.post(
        "/api/fabrica/impulso/plan",
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid, sin_sku],
            "subfamilia_por_listing": {str(lid): "aros", str(sin_sku): "aros"},
        },
    )
    assert r.status_code == 200, r.text
    assert [p["listing_id"] for p in r.json()["planes"]] == [lid]
    assert [n["listing_id"] for n in r.json()["no_lanzables"]] == [sin_sku]


def test_i5_ejecutar_amazon_no_disponible_502(escenario, monkeypatch):
    """No-bloq 3 (e6): sin credenciales, sin perfil o con Amazon caido,
    ejecutar responde 502, no 500 ni 422."""
    from test_retiro_anuncios import _bolsa

    from app.ads import archivar
    from app.ads.client import AdsApiError
    from app.ads.config import AdsConfigError

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-a")
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    cuerpo = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "motivo": "sin_pedidos",
        "huella": plan["huella"],
        "confirmacion": "SACAR 1 ANUNCIOS",
        "actor": "dueno",
    }
    for exc in (
        AdsConfigError("no existe el archivo de credenciales"),
        ValueError("se esperaba EXACTAMENTE 1 perfil aceptado, hay 0"),
        AdsApiError("503 de Amazon"),
    ):

        def _falla(platform, _exc=exc, **_kw):
            raise _exc

        monkeypatch.setattr(archivar, "preparar_escritor", _falla)
        r = cliente.post("/api/fabrica/retiro/ejecutar", headers=HEADERS, json=cuerpo)
        assert r.status_code == 502, (exc, r.text)


def test_r09r4_a03_actor_nul_rechazado_en_borde():
    """A03: lanzar, retiro y reponer comparten _actor_limpio: el NUL se
    rechaza en el borde, antes de mutar nada."""
    from pydantic import ValidationError

    api_fabrica, _fw = _modulos()
    with pytest.raises(ValidationError):
        api_fabrica.CuerpoLanzarImpulso(
            solicitud={
                "plataforma": "amazon_mx",
                "listing_ids": [1],
                "subfamilia_por_listing": {"1": "impulso"},
            },
            huella="a" * 64,
            confirmacion="LANZAR",
            actor="op\x00x",
        )
    with pytest.raises(ValidationError):
        api_fabrica.CuerpoRetiroEjecutar(
            plataforma="amazon_mx",
            listing_ids=[1],
            motivo="sin_pedidos",
            huella="b" * 64,
            confirmacion="RETIRAR",
            actor="op\x00x",
        )
    with pytest.raises(ValidationError):
        api_fabrica.CuerpoRetiroReponer(retiro_ids=[1], confirmacion="REPONER", actor="op\x00x")


def test_r09r4_a04_lanzar_traduce_abortar_a_422(monkeypatch):
    """A04: impulso_lanzar traduce fd.Abortar a 422, no deja un 500 crudo."""
    from contextlib import nullcontext

    from app import fabrica_datos as fd

    api_fabrica, fw = _modulos()

    def _boom(*args, **kwargs):
        raise fd.Abortar("amazon dijo no")

    monkeypatch.setattr(api_fabrica.io, "lanza", _boom)
    monkeypatch.setattr(api_fabrica, "_sugeridor_plataforma", lambda *a: None)
    monkeypatch.setattr(fw, "_conexion", lambda *a, **k: nullcontext(object()))
    cuerpo = api_fabrica.CuerpoLanzarImpulso(
        solicitud={
            "plataforma": "amazon_mx",
            "listing_ids": [1],
            "subfamilia_por_listing": {"1": "impulso"},
        },
        huella="c" * 64,
        confirmacion="LANZAR",
        actor="probador",
    )
    with pytest.raises(HTTPException) as ei:
        api_fabrica.impulso_lanzar("tok", cuerpo)
    assert ei.value.status_code == 422, ei.value.detail


def test_r09r5_g9_pausar_a_medias_502_no_500(escenario, monkeypatch):
    """R09-r5 B2b (G9): si Amazon rechaza a media pausa, la ruta
    responde 502 con detalle (no 500 pelado)."""
    from app import fabrica_datos as fd
    from app import impulso_io as io

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    (iid,) = conn.execute("SELECT id FROM impulso").fetchone()

    def _abortar(self, lote):
        raise fd.Abortar("PUT PAUSED de c-x rechazado (status 400)")

    monkeypatch.setattr(io.PausadorFabrica, "pausa", _abortar)
    r = cliente.post(
        f"/api/fabrica/impulso/{iid}/pausar",
        headers=HEADERS,
        json={"confirmacion": "PAUSAR IMPULSO"},
    )
    assert r.status_code == 502, r.text
    assert "rechazado" in r.text


def test_r09r5_g18_lotes_y_detalle_200_en_cada_estado(escenario):
    """R09-r5 B5 (G18): la lista y el detalle de lotes responden 200
    con un lote en cada estado posible (pausado no da KeyError)."""
    cliente, conn, _, _, _ = escenario
    conn.execute("ALTER TABLE fabrica_lote DROP CONSTRAINT fabrica_lote_estado_check")
    conn.execute(
        "ALTER TABLE fabrica_lote ADD CONSTRAINT fabrica_lote_estado_check"
        " CHECK (estado IN ('planeado', 'applied', 'failed', 'pausado', 'desarmado'))"
    )
    conn.commit()
    for estado in ("planeado", "applied", "failed", "pausado", "desarmado"):
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado, detalle) VALUES (%s, 'amazon_mx', 'aros',"
            " 'Base', 'go', 'h', '{}'::jsonb, 'shadow', %s, %s)",
            (f"lote-{estado}", estado, f"go: dueno ({estado})"),
        )
    conn.commit()
    r = cliente.get("/api/fabrica/lotes", params={"plataforma": "amazon_mx"})
    assert r.status_code == 200, r.text
    assert {x["estado"] for x in r.json()["items"]} >= {
        "planeado",
        "applied",
        "failed",
        "pausado",
        "desarmado",
    }
    for estado in ("planeado", "applied", "failed", "pausado", "desarmado"):
        r = cliente.get(f"/api/fabrica/lotes/lote-{estado}")
        assert r.status_code == 200, (estado, r.text)


def test_r09r5_a05_pausa_por_ruta_anota_dueno(escenario, monkeypatch):
    """R09-r5 B6 (A05): pausar por la ruta anota pausado_por='dueno'
    (nunca el default del vigia)."""
    from app import impulso_io as io

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    (iid, lote) = conn.execute("SELECT id, lote FROM impulso").fetchone()
    actores = {}
    Real = io.PausadorFabrica

    class Espia(Real):
        def __init__(self, conn, *, actor="impulso-vigia"):
            actores["actor"] = actor
            super().__init__(conn, actor=actor)

        def pausa(self, lote):
            conn.execute(
                "UPDATE fabrica_lote SET estado = 'pausado', pausado_por = %s WHERE lote = %s",
                (actores["actor"], lote),
            )
            conn.commit()

    monkeypatch.setattr(io, "PausadorFabrica", Espia)
    r = cliente.post(
        f"/api/fabrica/impulso/{iid}/pausar",
        headers=HEADERS,
        json={"confirmacion": "PAUSAR IMPULSO"},
    )
    assert r.status_code == 200, r.text
    assert actores["actor"] == "dueno"
    assert conn.execute(
        "SELECT pausado_por FROM fabrica_lote WHERE lote = %s", (lote,)
    ).fetchone() == ("dueno",)


def test_r09a_pausar_repetido_desarmado_y_sin_campanas_409(escenario, monkeypatch):
    """R09-A: pausar un lote que ya no se puede pausar (ya pausado,
    desarmado o sin campanas) responde 409 con el mensaje de la fabrica;
    el rechazo de Amazon a media pausa sigue en 502 (G9)."""
    from app import fabrica_datos as fd
    from app import fabrica_lotes as fl
    from app import impulso_io as io

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    _sugeridor_fijo_i5(monkeypatch)
    _ejecutor_siembra_i5(monkeypatch, conn)
    lid = _lid_de(conn, ids[0])
    sol = {
        "plataforma": "amazon_mx",
        "listing_ids": [lid],
        "subfamilia_por_listing": {str(lid): "aros"},
    }
    vista = cliente.post("/api/fabrica/impulso/plan", json=sol).json()
    r = cliente.post(
        "/api/fabrica/impulso/lanzar",
        headers=HEADERS,
        json={
            "solicitud": sol,
            "huella": vista["huella"],
            "confirmacion": vista["confirmacion_esperada"],
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    (iid, lote) = conn.execute("SELECT id, lote FROM impulso").fetchone()
    for orden, rol in enumerate(("category_exact", "auto_discovery"), start=1):
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack, readback_estado) VALUES (%s, %s, %s, 'campaign',"
            " '{}'::jsonb, 'applied', %s, '{}'::jsonb, 'ENABLED')",
            (lote, orden, rol, f"c-{rol}"),
        )
    conn.commit()

    def _pausa_segun_base(ctx, lote_, actor):
        estado = conn.execute(
            "SELECT estado FROM fabrica_lote WHERE lote = %s", (lote_,)
        ).fetchone()[0]
        if estado == "desarmado":
            raise fd.Abortar(f"lote {lote_} desarmado: nunca revive")
        if estado != "applied":
            raise fd.Abortar(f"lote {lote_} en {estado}: solo se pausa desde applied")
        hay = conn.execute(
            "SELECT 1 FROM fabrica_lote_paso WHERE lote = %s AND recurso = 'campaign'"
            " AND estado IN ('applied', 'failed') AND external_id IS NOT NULL LIMIT 1",
            (lote_,),
        ).fetchone()
        if hay is None:
            raise fd.Abortar(f"lote {lote_} sin campanas en fabrica_lote_paso: nada que pausado")
        conn.execute("UPDATE fabrica_lote SET estado = 'pausado' WHERE lote = %s", (lote_,))
        conn.commit()

    monkeypatch.setattr(io.PausadorFabrica, "_ctx_para", lambda self, lote_: object())
    monkeypatch.setattr(fl, "pausar_lote", _pausa_segun_base)

    def _pausa():
        return cliente.post(
            f"/api/fabrica/impulso/{iid}/pausar",
            headers=HEADERS,
            json={"confirmacion": "PAUSAR IMPULSO"},
        )

    r = _pausa()
    assert r.status_code == 200, r.text
    r = _pausa()
    assert r.status_code == 409, r.text
    assert "solo se pausa desde applied" in r.text
    conn.execute("UPDATE fabrica_lote SET estado = 'desarmado' WHERE lote = %s", (lote,))
    conn.commit()
    r = _pausa()
    assert r.status_code == 409, r.text
    assert "desarmado" in r.text
    conn.execute("UPDATE fabrica_lote SET estado = 'applied' WHERE lote = %s", (lote,))
    conn.execute("DELETE FROM fabrica_lote_paso WHERE lote = %s", (lote,))
    conn.commit()
    r = _pausa()
    assert r.status_code == 409, r.text
    assert "sin campanas" in r.text
    for orden, rol in enumerate(("category_exact", "auto_discovery"), start=1):
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack, readback_estado) VALUES (%s, %s, %s, 'campaign',"
            " '{}'::jsonb, 'applied', %s, '{}'::jsonb, 'ENABLED')",
            (lote, orden, rol, f"c-{rol}"),
        )
    conn.commit()

    def _pausa_rechazada(ctx, lote_, actor):
        raise fd.Abortar("PUT PAUSED rechazado por Amazon")

    monkeypatch.setattr(fl, "pausar_lote", _pausa_rechazada)
    r = _pausa()
    assert r.status_code == 502, r.text


def test_arreglos05_a_retiro_humano_put_403_cierra_y_vigia_no_reenvia(escenario, monkeypatch):
    """Revision de Devin del PR #746 (quinta pasada): en un retiro humano
    (`/api/fabrica/retiro/ejecutar`, AutorizacionHumana, decision_id None), si
    los LIST responden 200 ENABLED y el PUT devuelve 403, `_ejecuta_pendientes`
    no debe elevar `AdsApiError` (que daba 500 sin resultados por anuncio y
    dejaba abierta la intencion para que `reconcilia_intenciones` reenviara la
    pausa despues). Debe cerrar la intencion como rechazado, devolver 200 con
    el detalle por anuncio y el vigia no debe reenviar nada. Tambien ante un
    readback posterior 403 el endpoint devuelve 200 `pendiente` (no 500)."""
    import httpx
    from test_retiro_anuncios import _bolsa, _escritor, _fila

    from app.ads import archivar
    from tests.test_ads_write import _token_response, make_write_client

    cliente, conn, _, _, ids = escenario
    _db_i5(conn)
    lid = _lid_de(conn, ids[1])
    _bolsa(conn, lid, "ad-403")
    fila_ad = _fila("ad-403", "ENABLED")["ad-403"]

    def _handler_put_403(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        if request.method == "PUT" and request.url.path == "/sp/productAds":
            return httpx.Response(403, json={"code": "ACCESS_DENIED"})
        if request.method == "POST" and request.url.path == "/sp/productAds/list":
            return httpx.Response(200, json={"productAds": [fila_ad]})
        raise AssertionError(f"request inesperado: {request.method} {request.url.path}")

    escritor_403 = make_write_client(_handler_put_403, platform="amazon_mx")
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor_403)
    plan = cliente.post(
        "/api/fabrica/retiro/plan",
        json={"plataforma": "amazon_mx", "listing_ids": [lid], "motivo": "sin_pedidos"},
    ).json()
    r = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["retirados"] == 0 and cuerpo["total"] == 1
    assert cuerpo["anuncios"][0]["resultado"] == "rechazado"
    assert (
        conn.execute(
            "SELECT count(*) FROM anuncio_retiro_intencion WHERE cerrada_el IS NULL"
        ).fetchone()[0]
        == 0
    ), "la intencion rechazada debe quedar cerrada"

    # Con permisos restaurados, el vigia diario no reenvia la pausa rechazada.
    escritor_ok, puts_vigia = _escritor(_fila("ad-403", "ENABLED"))
    assert ra_reconcilia.reconcilia_intenciones(conn, escritor=escritor_ok) == []
    assert puts_vigia == [], "el vigia no debe reenviar una pausa humana rechazada"
    assert conn.execute("SELECT count(*) FROM anuncio_retiro").fetchone()[0] == 0

    # Segundo caso humano: PUT 207 y readback posterior 403 -> 200 pendiente, no 500.
    puts_rb: list[dict] = []

    def _handler_readback_403(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        if request.method == "PUT" and request.url.path == "/sp/productAds":
            puts_rb.append({"adId": "ad-403"})
            return httpx.Response(207, json={"productAds": {"success": [{"adId": "ad-403"}]}})
        if request.method == "POST" and request.url.path == "/sp/productAds/list":
            if puts_rb:
                return httpx.Response(403, json={"code": "ACCESS_DENIED"})
            return httpx.Response(200, json={"productAds": [fila_ad]})
        raise AssertionError(f"request inesperado: {request.method} {request.url.path}")

    escritor_rb = make_write_client(_handler_readback_403, platform="amazon_mx")
    monkeypatch.setattr(archivar, "preparar_escritor", lambda platform, **_kw: escritor_rb)
    r2 = cliente.post(
        "/api/fabrica/retiro/ejecutar",
        headers=HEADERS,
        json={
            "plataforma": "amazon_mx",
            "listing_ids": [lid],
            "motivo": "sin_pedidos",
            "huella": plan["huella"],
            "confirmacion": "SACAR 1 ANUNCIOS",
            "actor": "dueno",
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["anuncios"][0]["resultado"] == "pendiente"
