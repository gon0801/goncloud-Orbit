"""PROMOCIONES 01 P3: ingesta de Mercado Libre por `ingesta_promos(conn, "meli")`.

El transporte falso arma las tres lecturas con la FORMA real de `extraer.sh`:
`/seller-promotions/users/{seller}` devuelve `{results, paging.total}`,
`/seller-promotions/promotions/{id}/items` devuelve `{results, paging.searchAfter}`
y `/seller-promotions/items/{id}` devuelve una LISTA de objetos.

Cubre la matriz de fallos de la seccion 10 del diseno: 0 promociones, 401, 429
agotado, 404 aislado, seis fallos seguidos, un objeto donde va una lista,
repetir la corrida, la union por `ref_id` y la vista de la ultima corrida ok.
"""

from __future__ import annotations

import itertools
import os
import socket
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

from app.meli.client import ClienteMeli, MeliCredentials
from app.promos.meli import LectorMeli, ingesta_promos
from app.promos.modelo import fusionar

RAIZ = Path(__file__).resolve().parents[1]

ORDEN = (
    "0001_initial.sql",
    "0028_estimacion_venta.sql",
    "0033_ingest_run_llamadas.sql",
    "0035_spapi_listings_inventario.sql",
    "0036_ingest_run_platform.sql",
    "0039_precio.sql",
    "0047_familias.sql",
    "0053_precio02_canal_meli.sql",
    "0054_precio02_base.sql",
)

AHORA = datetime(2026, 12, 4, 12, 58, 0, tzinfo=UTC)
SELLER = 135734858

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_CONTADOR = itertools.count()


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


def _sql(nombre: str) -> str:
    return (RAIZ / "migrations" / nombre).read_text(encoding="utf-8")


@contextmanager
def _db():
    from psycopg import sql as pgsql

    dsn = _dsn_base()
    db = f"promos01p3m_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute(_sql(nombre))
        conn.execute(_sql("0109_promociones01.sql"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _activa(conn, item: str) -> None:
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado)"
        " VALUES (%s, %s, %s, 'active')"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (item, AHORA.date(), AHORA),
    )


# --- Formas reales de las tres lecturas (sonda.out.txt / extraer.sh) ---------

PROMO_DEAL = {
    "id": "P-MLM18117190",
    "type": "DEAL",
    "name": "Descuentos Navideños",
    "start_date": "2026-12-01T06:00:00.000Z",
    "finish_date": "2027-01-06T05:59:00.000Z",
    "deadline_date": "2027-01-06T05:59:00.000Z",
}

PROMO_LIGHTNING = {
    "id": "LGH-MLM1000",
    "type": "LIGHTNING",
    "name": "",
    "start_date": "2026-12-04T18:00:00.000Z",
    "finish_date": "2026-12-04T22:00:00.000Z",
    "deadline_date": "2026-12-04T17:00:00.000Z",
}

REF_RELAMPAGO = "CANDIDATE-MLM2-75760427123"


def _item(
    item: str,
    *,
    status: str = "candidate",
    price: float = 1189.0,
    original: float = 1189.0,
    minimo: float = 1129.54,
    maximo: float = 951.2,
    sugerido: float = 980.0,
    ref_id: str | None = None,
    promo_id: str | None = None,
    tipo: str | None = None,
) -> dict:
    fila = {
        "id": item,
        "status": status,
        "price": price,
        "original_price": original,
        "min_discounted_price": minimo,
        "max_discounted_price": maximo,
        "suggested_discounted_price": sugerido,
        "meli_percentage": None,
        "seller_percentage": None,
        "stock": {"min": 1, "max": 5},
        "ref_id": ref_id,
    }
    if promo_id is not None:
        # La lectura 3 trae el id y el type de la promocion en la misma fila.
        fila["id"] = promo_id
        fila["type"] = tipo
        fila["item_id"] = item
    return fila


def _item_lectura3(item: str, promo_id: str, tipo: str, **cambios) -> dict:
    fila = _item(item, promo_id=promo_id, tipo=tipo, **cambios)
    # En la lectura 3 la publicacion viaja en la ruta, no en `id`.
    fila["item_id"] = item
    return fila


class MeliFalso:
    """Transporte falso de las tres lecturas, con inyeccion de fallos."""

    def __init__(
        self,
        *,
        promociones: object | None = None,
        por_promocion: dict[str, object] | None = None,
        por_item: dict[str, object] | None = None,
    ) -> None:
        self.promociones = promociones
        self.por_promocion = por_promocion or {}
        self.por_item = por_item or {}
        self.llamadas: list[str] = []

    @staticmethod
    def _respuesta(valor: object) -> httpx.Response:
        if isinstance(valor, httpx.Response):
            return valor
        return httpx.Response(200, json=valor)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.llamadas.append(path)
        if path == "/users/me":
            return httpx.Response(200, json={"id": SELLER})
        if path == f"/seller-promotions/users/{SELLER}":
            if self.promociones is None:
                return httpx.Response(200, json={"results": [], "paging": {"total": 0}})
            return self._respuesta(self.promociones)
        if path.startswith("/seller-promotions/promotions/"):
            promo_id = path.split("/")[3]
            return self._respuesta(self.por_promocion.get(promo_id, {"results": [], "paging": {}}))
        if path.startswith("/seller-promotions/items/"):
            item = path.rsplit("/", 1)[-1]
            if item not in self.por_item:
                return httpx.Response(404, json={"message": "not found"})
            return self._respuesta(self.por_item[item])
        return httpx.Response(404, json={"message": "ruta no simulada"})


def _cliente(fake: MeliFalso) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials("token-de-prueba"),
        transport=httpx.MockTransport(fake),
        max_intentos=1,
        plazo_s=600,
    )


def _corre(conn, fake: MeliFalso, *, dormir=None, activos=()):
    for item in activos:
        _activa(conn, item)
    return ingesta_promos(
        conn,
        "meli",
        cliente=_cliente(fake),
        dormir=dormir or (lambda _segundos: None),
        ahora=AHORA,
    )


def _filas(conn, run_id: int | None = None):
    if run_id is None:
        return conn.execute(
            "SELECT fuente, promo_ref, clave_oferta, externo, estado, precio_lista,"
            " precio_promo, moneda, tipo, es_invitacion"
            " FROM promo_observacion ORDER BY id"
        ).fetchall()
    return conn.execute(
        "SELECT fuente, promo_ref, clave_oferta, externo, estado, precio_lista,"
        " precio_promo, moneda, tipo, es_invitacion"
        " FROM promo_observacion WHERE ingest_run_id = %s ORDER BY id",
        (run_id,),
    ).fetchall()


def _corrida(conn, run_id: int) -> tuple:
    return conn.execute(
        "SELECT ok, rows_written, rows_skipped, skip_reason, llamadas FROM ingest_run"
        " WHERE id = %s",
        (run_id,),
    ).fetchone()


# --- Escenarios --------------------------------------------------------------


@_skip_sin_pg
def test_cero_promociones_con_total_cero_queda_ok():
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [], "paging": {"total": 0}},
            por_item={"MLM1": [], "MLM2": []},
        )
        resultado = _corre(conn, fake, activos=("MLM1", "MLM2"))
        assert resultado.ok is True
        assert resultado.escritos == 0
        assert resultado.omitidos == 0
        assert _corrida(conn, resultado.run_id)[0] is True
        assert _filas(conn) == []


@_skip_sin_pg
def test_un_401_es_fatal_y_no_escribe_ni_marca_nada_terminado():
    with _db() as conn:
        fake = MeliFalso(promociones=httpx.Response(401, json={"message": "invalid_token"}))
        resultado = _corre(conn, fake, activos=("MLM1",))
        assert resultado.ok is False
        assert _filas(conn) == []
        ok, escritas, _omitidas, motivo, _llamadas = _corrida(conn, resultado.run_id)
        assert ok is False
        assert escritas == 0
        assert "401" in motivo


@_skip_sin_pg
def test_un_429_agotado_es_fatal_sin_filas():
    esperas: list[float] = []
    with _db() as conn:
        fake = MeliFalso(
            promociones=httpx.Response(429, headers={"Retry-After": "3"}, json={}),
        )
        resultado = _corre(conn, fake, activos=("MLM1",), dormir=esperas.append)
        assert resultado.ok is False
        assert resultado.llamadas == 4  # /users/me + 3 intentos de la lectura 1
        assert esperas == [3.0, 4.0]  # Retry-After anunciado, luego el backoff
        assert _filas(conn) == []
        assert _corrida(conn, resultado.run_id)[0] is False


@_skip_sin_pg
def test_un_404_aislado_va_a_rows_skipped_y_la_corrida_queda_ok():
    # Seis publicaciones (el 20 % de una: 1 de 6 = 16.7 %); el 404 de una sola
    # no tumba la foto, igual que 1 de las 71 de produccion.
    activos = ("MLM1", "MLM2", "MLM3", "MLM4", "MLM5", "MLM6")
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [PROMO_DEAL], "paging": {"total": 1}},
            por_promocion={PROMO_DEAL["id"]: {"results": [], "paging": {}}},
            por_item={
                item: (httpx.Response(404, json={}) if item == "MLM2" else []) for item in activos
            },
        )
        resultado = _corre(conn, fake, activos=activos)
        assert resultado.ok is True
        assert resultado.omitidos == 1
        assert "publicacion_sin_leer" in resultado.skip_reason
        ok, _escritas, omitidas, _motivo, _llamadas = _corrida(conn, resultado.run_id)
        assert ok is True
        assert omitidas == 1


@_skip_sin_pg
def test_seis_fallos_seguidos_son_fatales():
    activos = tuple(f"MLM{i}" for i in range(1, 11))
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [], "paging": {"total": 0}},
            por_item={item: httpx.Response(404, json={}) for item in activos[:6]},
        )
        resultado = _corre(conn, fake, activos=activos)
        assert resultado.ok is False
        assert "seguidas" in resultado.skip_reason
        assert _filas(conn) == []


@_skip_sin_pg
def test_un_objeto_donde_va_una_lista_es_fatal():
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [], "paging": {"total": 0}},
            por_item={"MLM1": {"result": ["no es una lista"]}},
        )
        resultado = _corre(conn, fake, activos=("MLM1",))
        assert resultado.ok is False
        assert "lista" in resultado.skip_reason
        assert _filas(conn) == []


def _fake_completo() -> MeliFalso:
    return MeliFalso(
        promociones={"results": [PROMO_DEAL, PROMO_LIGHTNING], "paging": {"total": 2}},
        por_promocion={
            PROMO_DEAL["id"]: {"results": [_item("MLM1")], "paging": {}},
            PROMO_LIGHTNING["id"]: {
                "results": [
                    _item(
                        "MLM2",
                        status="started",
                        price=840.65,
                        original=989.0,
                        minimo=890.1,
                        maximo=890.1,
                        sugerido=840.65,
                        ref_id=REF_RELAMPAGO,
                    )
                ],
                "paging": {},
            },
        },
        por_item={
            "MLM1": [
                _item_lectura3("MLM1", PROMO_DEAL["id"], "DEAL"),
                _item_lectura3(
                    "MLM1",
                    "PRICE_DISCOUNT",
                    "PRICE_DISCOUNT",
                    minimo=1129.55,
                    maximo=1129.55,
                    sugerido=1129.55,
                ),
            ],
            "MLM2": [
                _item_lectura3(
                    "MLM2",
                    PROMO_LIGHTNING["id"],
                    "LIGHTNING",
                    status="started",
                    price=840.65,
                    original=989.0,
                    minimo=890.1,
                    maximo=890.1,
                    sugerido=840.65,
                    ref_id=REF_RELAMPAGO,
                )
            ],
        },
    )


@_skip_sin_pg
def test_repetir_la_corrida_no_duplica_filas_dentro_de_su_corrida():
    with _db() as conn:
        primera = _corre(conn, _fake_completo(), activos=("MLM1", "MLM2"))
        assert primera.ok is True
        escritas_primera = len(_filas(conn, primera.run_id))
        segunda = _corre(conn, _fake_completo(), activos=("MLM1", "MLM2"))
        assert segunda.ok is True
        assert segunda.escritos == escritas_primera
        duplicadas = conn.execute(
            "SELECT count(*) FROM ("
            "  SELECT ingest_run_id, platform, fuente, promo_ref, clave_oferta, externo"
            "    FROM promo_observacion"
            "   GROUP BY 1, 2, 3, 4, 5, 6 HAVING count(*) > 1"
            ") x"
        ).fetchone()[0]
        assert duplicadas == 0
        assert len(_filas(conn)) == 2 * escritas_primera


@_skip_sin_pg
def test_el_mismo_ref_id_en_las_lecturas_2_y_3_se_une_en_una_oferta():
    with _db() as conn:
        resultado = _corre(conn, _fake_completo(), activos=("MLM1", "MLM2"))
        assert resultado.ok is True
        filas = _filas(conn)
        relampagos = [fila for fila in filas if fila[1] == PROMO_LIGHTNING["id"]]
        assert {fila[0] for fila in relampagos} == {"por_promocion", "por_publicacion"}
        assert {fila[2] for fila in relampagos} == {REF_RELAMPAGO}

        # El modelo une las dos lecturas en UNA oferta (misma llave) y prefiere
        # el estado mas vivo.
        lector = LectorMeli(
            _cliente(_fake_completo()),
            dormir=lambda _segundos: None,
        )
        lectura = lector.leer(["MLM1", "MLM2"], {})
        unidas = fusionar(lectura.ofertas)
        claves = [oferta.union for oferta in unidas]
        assert len(claves) == len(set(claves))
        lightning = [o for o in unidas if o.promo_ref == PROMO_LIGHTNING["id"]]
        assert len(lightning) == 1
        assert lightning[0].estado == "activa"


@_skip_sin_pg
def test_el_monto_guardado_es_decimal_con_su_moneda():
    with _db() as conn:
        resultado = _corre(conn, _fake_completo(), activos=("MLM1", "MLM2"))
        assert resultado.ok is True
        fila = conn.execute(
            "SELECT precio_lista, precio_sugerido, moneda FROM promo_observacion"
            " WHERE fuente = 'por_promocion' AND externo = 'MLM1'"
        ).fetchone()
    assert fila[0] == Decimal("1189.0000")
    assert fila[1] == Decimal("980.0000")
    assert fila[2] == "MXN"


@_skip_sin_pg
def test_un_tipo_no_registrado_conserva_su_codigo_en_la_historia():
    # Regla 3: `tipo` guarda el codigo observado (MARKETPLACE_CAMPAIGN), no la
    # constante `desconocido`; la politica si queda en desconocido y no se
    # evalua. Asi P5 podra reclasificar la historia cuando registre el tipo.
    promo = {
        "id": "P-MLM999",
        "type": "MARKETPLACE_CAMPAIGN",
        "name": "Campana de la plataforma",
        "start_date": "2026-12-01T06:00:00.000Z",
        "finish_date": "2027-01-06T05:59:00.000Z",
        "deadline_date": "2027-01-06T05:59:00.000Z",
    }
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [promo], "paging": {"total": 1}},
            por_promocion={promo["id"]: {"results": [_item("MLM1")], "paging": {}}},
            por_item={"MLM1": []},
        )
        resultado = _corre(conn, fake, activos=("MLM1",))
        assert resultado.ok is True
        fila = conn.execute(
            "SELECT tipo, paga, es_invitacion FROM promo_observacion WHERE fuente = 'por_promocion'"
        ).fetchone()
    assert fila == ("MARKETPLACE_CAMPAIGN", "desconocido", False)


def test_tipo_de_conserva_el_codigo_real_de_un_tipo_no_registrado():
    from app.promos.modelo import tipo_de

    tipo = tipo_de("meli", " marketplace_campaign ")
    assert tipo.codigo == "MARKETPLACE_CAMPAIGN"
    assert tipo.paga_por_defecto == "desconocido"
    assert tipo.es_invitacion is False
    assert tipo.se_puede_aplicar is False
    # Lo que si esta registrado no cambia.
    assert tipo_de("meli", "DEAL").codigo == "DEAL"
    assert tipo_de("meli", None).codigo == "desconocido"


# --- Regla 9: `results: null` con `paging.total = 0` (produccion 2026-12-05) --


def _promo(promo_id: str, tipo: str, nombre: str) -> dict:
    return {
        "id": promo_id,
        "type": tipo,
        "name": nombre,
        "start_date": "2026-12-01T06:00:00.000Z",
        "finish_date": "2027-01-06T05:59:00.000Z",
        "deadline_date": "2027-01-06T05:59:00.000Z",
    }


@_skip_sin_pg
def test_lectura_2_con_results_null_y_total_cero_es_lista_vacia():
    # Forma real de P-MLM18011020 (SMART) y P-MLM18013026 (PRICE_MATCHING):
    # `/promotions/{id}/items` responde `{"results": null, "paging": {"total": 0,
    # "limit": 50}}` para promociones validas sin articulos. No debe tumbar la
    # corrida ni perder las ofertas de las otras promociones.
    con_articulos = _promo("P-MLM18117190", "DEAL", "Descuentos Navidenos")
    sin_articulos = _promo("P-MLM18011020", "SMART", "Smart")
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [con_articulos, sin_articulos], "paging": {"total": 2}},
            por_promocion={
                con_articulos["id"]: {"results": [_item("MLM1")], "paging": {}},
                sin_articulos["id"]: {"results": None, "paging": {"total": 0, "limit": 50}},
            },
            por_item={"MLM1": []},
        )
        resultado = _corre(conn, fake, activos=("MLM1",))
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 1
        assert [(fila[0], fila[1], fila[3]) for fila in _filas(conn)] == [
            ("por_promocion", con_articulos["id"], "MLM1")
        ]
        assert _corrida(conn, resultado.run_id)[0] is True


@_skip_sin_pg
def test_lectura_2_con_results_null_y_total_no_cero_sigue_siendo_contrato_roto():
    # results=None solo es lista vacia cuando paging.total = 0. Un total
    # distinto (o un paging ausente/no-dict) sigue siendo contrato roto.
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": [PROMO_DEAL], "paging": {"total": 1}},
            por_promocion={
                PROMO_DEAL["id"]: {"results": None, "paging": {"total": 5, "limit": 50}}
            },
        )
        resultado = _corre(conn, fake, activos=())
        assert resultado.ok is False
        assert "lista" in resultado.skip_reason
        assert _filas(conn) == []


@_skip_sin_pg
def test_lectura_1_con_results_null_y_total_cero_queda_ok_sin_ofertas():
    with _db() as conn:
        fake = MeliFalso(
            promociones={"results": None, "paging": {"total": 0, "limit": 50}},
            por_item={"MLM1": []},
        )
        resultado = _corre(conn, fake, activos=("MLM1",))
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 0
        assert _filas(conn) == []


def test_p3_sh_compara_booleano_postgres_sin_cast_text():
    # `(...)::text` devuelve 'true'/'false', que nunca es igual a 't': el paso 0
    # fallaba siempre aun con la 0109 aplicada. Sin cast, psql (tuples only)
    # entrega 't'/'f' y la comparacion funciona.
    script = (RAIZ / "docs" / "evidencia" / "promociones-01" / "despliegue" / "p3.sh").read_text(
        encoding="utf-8"
    )
    assert "::text" not in script
    assert '"$aplicada" != "t"' in script
    assert "tr -d '[:space:]'" in script


# --- El contrato de `get_lista` (sin base) -----------------------------------


def _cliente_que_responde(respuesta: httpx.Response) -> ClienteMeli:
    def handler(_request: httpx.Request) -> httpx.Response:
        return respuesta

    return ClienteMeli(
        MeliCredentials("token-de-prueba"),
        transport=httpx.MockTransport(handler),
        max_intentos=1,
        plazo_s=600,
    )


def test_get_lista_rechaza_rutas_fuera_del_contrato():
    from app.meli.client import ReputacionError

    cliente = _cliente_que_responde(httpx.Response(200, json=[]))
    for ruta in (
        "/seller-promotions/items/MLM1?app_version=v2",
        "/seller-promotions/items/BOGUS1",
        "/items/MLM1",
    ):
        with pytest.raises(ReputacionError, match="fuera del contrato"):
            cliente.get_lista(ruta, {"app_version": "v2"})


def test_get_lista_exige_objetos_y_actualiza_el_estado_con_retry_after():
    from app.meli.client import ReputacionError

    objeto = _cliente_que_responde(httpx.Response(200, json={"results": []}))
    with pytest.raises(ReputacionError, match="lista"):
        objeto.get_lista("/seller-promotions/items/MLM1", {"app_version": "v2"})
    assert objeto.ultimo_estado == 200

    suelto = _cliente_que_responde(httpx.Response(200, json=["texto"]))
    with pytest.raises(ReputacionError, match="no-objeto"):
        suelto.get_lista("/seller-promotions/items/MLM1", {"app_version": "v2"})

    espera = _cliente_que_responde(httpx.Response(429, headers={"Retry-After": "7"}, json={}))
    with pytest.raises(ReputacionError):
        espera.get_lista("/seller-promotions/items/MLM1", {"app_version": "v2"})
    assert espera.ultimo_estado == 429
    assert espera.ultimo_retry_after == 7.0
