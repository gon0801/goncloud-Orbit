"""MELI ADS 01 (bloque M2): fuente solo GET e ingesta diaria + backfill.

Cubre los siete casos (a)-(g) de la fila 1 de la matriz de fallos del diseno,
llamando la funcion de entrada real `app.meli_ads.ingesta.ingestar_meli_ads`
contra Postgres de prueba. El cliente HTTP es un doble que imita la forma real
de Product Ads (`/advertising/advertisers`, `campaigns/search` y `ads/search`
con `aggregation_type=ITEM`): las metricas de una respuesta son la suma del
rango pedido, como en la API.

Casos de la matriz:
(a) 429 con `Retry-After` se recupera con espera `max(Retry-After, 2^k)`.
(b) 401 fail-closed: sin reintento y sin una sola escritura.
(c) descuadre `SUM(anuncio) != SUM(campana)` y `HTTP 200` vacio: rollback y
    `ingest_run.ok = false`.
(d) atribucion nueva y cancelada (`0 -> 500 -> 0`) no duplica ni se atasca.
(e) `active -> paused -> active` y `$240 -> $288 -> $240` reflejan el valor real.
(f) anuncio ausente en la ultima corrida `ok` deja de salir en la vista.
(g) `--backfill-dias` no vacia `v_meli_ads_*_estado_actual`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from helpers.pg import db_desde_template
from test_fabrica_f2 import _skip_db
from test_schema import _test_dsn

from app.meli.client import PaseVencidoError, ReputacionError
from app.meli_ads.fuente import FuenteMeliAds, FuenteMeliAdsError
from app.meli_ads.ingesta import ingestar_meli_ads
from app.meli_ads.permalink import permalink_valido

AHORA = dt.datetime(2026, 11, 29, 20, 0, tzinfo=dt.UTC)
AYER = dt.date(2026, 11, 28)
INICIO_7D = dt.date(2026, 11, 22)
PERMALINK = "https://articulo.mercadolibre.com.mx/MLM-123456-cosa"


def _metricas(cost="0", total="0", *, clicks=0):
    return {
        "clicks": clicks,
        "prints": 100,
        "cost": cost,
        "direct_amount": total,
        "indirect_amount": "0",
        "total_amount": total,
        "units_quantity": 0,
        # Nombres REALES de Product Ads v2 (`direct_units` no existe: 400).
        "direct_units_quantity": 0,
        "indirect_units_quantity": 0,
        "organic_units_quantity": 0,
        "sov": "0",
    }


# Conjunto exacto de metricas que MeLi Product Ads v2 acepta en `metrics=`
# (sonda GET real 2026-11-27/26, advertiser 103273). `direct_units` e
# `indirect_units` NO existen: pedirlos devuelve HTTP 400 BAD_REQUEST.
METRICAS_QUE_ACEPTA_MELI = frozenset(
    {
        "cost",
        "direct_amount",
        "indirect_amount",
        "total_amount",
        "clicks",
        "prints",
        "units_quantity",
        "organic_units_quantity",
        "sov",
        "direct_units_quantity",
        "indirect_units_quantity",
    }
)

# Metricas enteras (el resto son montos y viajan como texto decimal).
_ENTERAS = METRICAS_QUE_ACEPTA_MELI - {
    "cost",
    "direct_amount",
    "indirect_amount",
    "total_amount",
    "sov",
}


class ApiFalsa:
    """Doble de Product Ads: agrega por rango como el API real."""

    def __init__(self) -> None:
        self.campanas: dict[str, dict] = {}
        self.anuncios: dict[str, dict] = {}
        self.llamadas: list[tuple[str, dict]] = []
        self.fallos: list[Exception | None] = []

    # --- guion -----------------------------------------------------------
    def campana(self, campaign_id: str, *, budget="240", status="active", acos_target=20):
        self.campanas[campaign_id] = {
            "nombre": f"Campana {campaign_id}",
            "budget": budget,
            "status": status,
            "strategy": "budget",
            "acos_target": acos_target,
            "dias": {},
        }
        return self

    def anuncio(self, item_id: str, *, campaign_id="C1", ad_status="active", status_raw=None):
        self.anuncios[item_id] = {
            "titulo": f"Publicacion {item_id}",
            "permalink": PERMALINK,
            "campaign_id": campaign_id,
            "ad_status": ad_status,
            "status_raw": status_raw if status_raw is not None else ad_status,
            "recommended": True,
            "dias": {},
        }
        return self

    def dia(self, entidad: str, fecha: dt.date, metricas: dict) -> ApiFalsa:
        tabla = self.campanas if entidad in self.campanas else self.anuncios
        tabla[entidad]["dias"][fecha] = metricas
        return self

    # --- contrato del cliente --------------------------------------------
    def _suma(self, dias: dict, desde: str, hasta: str) -> dict:
        inicio, fin = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
        total = {"clicks": 0, "prints": 0, "units_quantity": 0}
        dinero = {"cost": Decimal(0), "direct_amount": Decimal(0), "total_amount": Decimal(0)}
        for fecha, metricas in dias.items():
            if inicio <= fecha <= fin:
                for clave in total:
                    total[clave] += int(metricas[clave])
                for clave in dinero:
                    dinero[clave] += Decimal(str(metricas[clave]))
        salida = {m: str(v) for m, v in dinero.items()}
        salida["indirect_amount"] = "0"
        salida.update(total)
        return salida

    def get(self, path: str, params: dict | None = None) -> tuple[dict, dt.datetime]:
        params = dict(params or {})
        self.llamadas.append((path, params))
        if self.fallos:
            fallo = self.fallos.pop(0)
            if fallo is not None:
                raise fallo
        if path.endswith("/advertisers"):
            return {"advertisers": [{"advertiser_id": 103273, "site_id": "MLM"}]}, AHORA
        desde, hasta = params["date_from"], params["date_to"]
        if path.endswith("/campaigns/search"):
            return {
                "paging": {"total": len(self.campanas)},
                "results": [
                    {
                        "id": campaign_id,
                        "name": datos["nombre"],
                        "status": datos["status"],
                        "budget": datos["budget"],
                        "acos_target": datos["acos_target"],
                        "strategy": datos["strategy"],
                        "metrics": self._suma(datos["dias"], desde, hasta),
                    }
                    for campaign_id, datos in self.campanas.items()
                ],
            }, AHORA
        if path.endswith("/ads/search"):
            if params.get("aggregation_type") != "ITEM":
                raise AssertionError("ads/search debe pedir aggregation_type=ITEM")
            return {
                "paging": {"total": len(self.anuncios)},
                "results": [
                    {
                        "item_id": item_id,
                        "title": datos["titulo"],
                        "permalink": datos["permalink"],
                        "campaign_id": datos["campaign_id"],
                        "ad_status": datos["ad_status"],
                        "status": datos["ad_status"],
                        "status_raw": datos["status_raw"],
                        "recommended": datos["recommended"],
                        "metrics": self._suma(datos["dias"], desde, hasta),
                    }
                    for item_id, datos in self.anuncios.items()
                ],
            }, AHORA
        raise AssertionError(f"ruta inesperada: {path}")


class ClienteConFallos:
    """Envuelve la API falsa y falla ANTES de responder, como el cliente real."""

    def __init__(self, api: ApiFalsa, fallos: list[Exception | None]) -> None:
        self._api = api
        self._fallos = list(fallos)
        self.ultimo_estado: int | None = None
        self.ultimo_retry_after: float | None = None
        self.dormido: list[float] = []

    def get(self, path: str, params: dict | None = None):
        if self._fallos:
            fallo = self._fallos.pop(0)
            self.ultimo_estado = getattr(fallo, "estado", None)
            self.ultimo_retry_after = getattr(fallo, "retry_after", None)
            raise fallo
        self.ultimo_estado = 200
        self.ultimo_retry_after = None
        return self._api.get(path, params)


def _error(mensaje: str, *, estado: int | None = None, retry_after: float | None = None):
    exc = ReputacionError(mensaje)
    exc.estado = estado  # type: ignore[attr-defined]
    exc.retry_after = retry_after  # type: ignore[attr-defined]
    return exc


def _run_ok(conn: psycopg.Connection, source: str = "meli_ads_detalle") -> bool:
    return (
        conn.execute(
            "SELECT ok FROM ingest_run WHERE source = %s ORDER BY id DESC LIMIT 1", (source,)
        ).fetchone()[0]
        is True
    )


def _cuenta(conn: psycopg.Connection, tabla: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]  # noqa: S608


@_skip_db
def test_permalink_estricto_solo_https_mercadolibre_mx():
    assert permalink_valido(PERMALINK) == PERMALINK
    assert permalink_valido("https://www.mercadolibre.com.mx/x") is not None
    for malo in (
        None,
        "",
        "http://articulo.mercadolibre.com.mx/x",
        "https://mercadolibre.com/x",
        "https://mercadolibre.com.mx.evil.com/x",
        "https://evilmercadolibre.com.mx/x",
        "https://articulo.mercadolibre.com.ar/x",
        "javascript:alert(1)",
    ):
        assert permalink_valido(malo) is None, malo


@_skip_db
def test_ingesta_normal_escribe_metricas_diarias_foto_y_30d():
    api = ApiFalsa().campana("C1").anuncio("MLM1").campana("C2").anuncio("MLM2", campaign_id="C2")
    for dia in (INICIO_7D, AYER):
        api.dia("C1", dia, _metricas(cost="10", total="100", clicks=5))
        api.dia("MLM1", dia, _metricas(cost="10", total="100", clicks=5))
    api.campana("C2", budget="0", status="paused", acos_target=None)
    api.dia("C2", AYER, _metricas(cost="0", total="0"))
    api.dia("MLM2", AYER, _metricas(cost="0", total="0"))

    with db_desde_template("orbit_meli_ads_ing", base=_test_dsn(), autocommit=True) as (conn, _):
        resumen = ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        assert resumen["ok"] is True
        assert _run_ok(conn)

        # 7 dias cerrados por campana y anuncio, sin el dia en curso.
        assert _cuenta(conn, "meli_ads_campana_obs") == 14
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 14
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_campana_obs WHERE metric_date = %s", (AYER,)
            ).fetchone()[0]
            == 2
        )
        # Foto actual: una fila por entidad en la corrida.
        assert _cuenta(conn, "meli_ads_campana_estado_obs") == 2
        assert _cuenta(conn, "meli_ads_anuncio_estado_obs") == 2
        estados = dict(
            conn.execute(
                "SELECT campaign_id, budget FROM v_meli_ads_campana_estado_actual"
            ).fetchall()
        )
        assert estados == {"C1": Decimal("240.0000"), "C2": Decimal("0.0000")}

        # El agregado 30d del API confirma ceros y contrasta atribucion tardia.
        fila = conn.execute(
            "SELECT cost_30d_api, total_amount_30d_api FROM v_meli_ads_anuncio_estado_actual"
            " WHERE item_id = 'MLM1'"
        ).fetchone()
        assert fila == (Decimal("20.0000"), Decimal("200.0000"))

        # Cero escrituras fuera del subsistema.
        assert _cuenta(conn, "ads_metric_observation") == 0
        assert _cuenta(conn, "apply_queue") == 0
        # Nada se pide fuera de los endpoints de Product Ads.
        rutas = {ruta for ruta, _ in api.llamadas}
        assert all("/advertising/" in ruta or ruta.endswith("/advertisers") for ruta in rutas)
        assert not any("POST" in ruta for ruta in rutas)


@_skip_db
def test_ingesta_429_con_retry_after_se_recupera_y_401_es_fail_closed():
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    api.dia("C1", AYER, _metricas(cost="10", total="100"))
    api.dia("MLM1", AYER, _metricas(cost="10", total="100"))

    cliente = ClienteConFallos(
        api, [_error("MeLi GET x: agotados 1 intentos (ultimo 429)", estado=429, retry_after=7)]
    )
    with db_desde_template("orbit_meli_ads_429", base=_test_dsn(), autocommit=True) as (conn, _):
        resumen = ingestar_meli_ads(
            conn, cliente, ahora=AHORA, dias=7, dormir=cliente.dormido.append
        )
        assert resumen["ok"] is True
        # max(Retry-After=7, 2^1=2) = 7
        assert cliente.dormido == [7]
        assert _cuenta(conn, "meli_ads_campana_obs") >= 1

    # 401: fail-closed inmediato, sin reintento y sin escribir nada.
    api_401 = ApiFalsa().campana("C1").anuncio("MLM1")
    api_401.dia("C1", AYER, _metricas(cost="10", total="100"))
    api_401.dia("MLM1", AYER, _metricas(cost="10", total="100"))
    cliente401 = ClienteConFallos(api_401, [PaseVencidoError("MeLi GET x: 401")])
    cliente401.ultimo_estado = 401
    with db_desde_template("orbit_meli_ads_401", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(Exception, match="401|pase"):
            ingestar_meli_ads(
                conn, cliente401, ahora=AHORA, dias=7, dormir=cliente401.dormido.append
            )
        assert cliente401.dormido == []
        assert _cuenta(conn, "meli_ads_campana_obs") == 0
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0
        assert (
            conn.execute(
                "SELECT ok, skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
            is False
        )

    # 403 tampoco se reintenta.
    api_403 = ApiFalsa().campana("C1").anuncio("MLM1")
    api_403.dia("C1", AYER, _metricas(cost="10", total="100"))
    api_403.dia("MLM1", AYER, _metricas(cost="10", total="100"))
    cliente403 = ClienteConFallos(api_403, [_error("MeLi GET x -> 403", estado=403)])
    with db_desde_template("orbit_meli_ads_403", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="403"):
            ingestar_meli_ads(
                conn, cliente403, ahora=AHORA, dias=7, dormir=cliente403.dormido.append
            )
        assert cliente403.dormido == []


@_skip_db
def test_dia_viejo_descuadrado_conserva_lo_guardado_y_no_frena_el_corte():
    """Produccion 2026-12-24 a 28: un dia ya guardado dejo de conciliar en la
    relectura y congelo la foto cinco dias."""
    viejo = AYER - dt.timedelta(days=2)
    sin_fila = AYER - dt.timedelta(days=3)
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    for dia in (sin_fila, viejo, AYER):
        api.dia("C1", dia, _metricas(cost="10", total="100"))
        api.dia("MLM1", dia, _metricas(cost="10", total="100"))
    api.dia("MLM1", sin_fila, _metricas(cost="7", total="100"))

    with db_desde_template("orbit_meli_ads_cuar", base=_test_dsn(), autocommit=True) as (conn, _):
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        api.dia("MLM1", viejo, _metricas(cost="8", total="100"))
        api.dia("C1", AYER, _metricas(cost="12", total="100"))
        api.dia("MLM1", AYER, _metricas(cost="12", total="100"))

        resumen = ingestar_meli_ads(conn, api, ahora=AHORA + dt.timedelta(hours=4), dias=7)

        assert resumen["ok"] is True
        assert resumen["dias_sin_conciliar"] == [sin_fila, viejo]
        costos = dict(
            conn.execute(
                "SELECT metric_date, cost FROM v_meli_ads_anuncio_latest WHERE item_id = 'MLM1'"
            ).fetchall()
        )
        assert costos[viejo] == Decimal("10")
        assert costos[AYER] == Decimal("12")
        assert sin_fila not in costos
        ok, motivo = conn.execute(
            "SELECT ok, skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert ok is True
        assert f"no concilia el cost de {viejo.isoformat()}" in motivo


@_skip_db
def test_ingesta_descuadre_y_respuesta_vacia_hacen_rollback_y_ok_false():
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    api.dia("C1", AYER, _metricas(cost="10", total="100"))
    api.dia("MLM1", AYER, _metricas(cost="11", total="100"))  # descuadre de $1

    with db_desde_template("orbit_meli_ads_desc", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="concilia"):
            ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        assert _cuenta(conn, "meli_ads_campana_obs") == 0
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0
        assert (
            conn.execute("SELECT ok FROM ingest_run ORDER BY id DESC LIMIT 1").fetchone()[0]
            is False
        )

    # HTTP 200 con 0 campanas: jamas se sella ok (una vista vacia cerraria
    # propuestas abiertas como ausentes).
    vacia = ApiFalsa()
    with db_desde_template("orbit_meli_ads_vacia", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="vacia"):
            ingestar_meli_ads(conn, vacia, ahora=AHORA, dias=7)
        assert conn.execute(
            "SELECT ok, skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
        ).fetchone() == (False, "respuesta vacia: 0 campanas")

    # 0 anuncios con campanas tambien es una foto invalida.
    sin_anuncios = ApiFalsa().campana("C1")
    sin_anuncios.dia("C1", AYER, _metricas(cost="0", total="0"))
    with db_desde_template("orbit_meli_ads_sin_ads", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        with pytest.raises(FuenteMeliAdsError, match="vacia"):
            ingestar_meli_ads(conn, sin_anuncios, ahora=AHORA, dias=7)
        assert conn.execute(
            "SELECT ok, skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
        ).fetchone() == (False, "respuesta vacia: 0 anuncios")


@_skip_db
def test_ingesta_ciclo_0_500_0_no_duplica_ni_se_atasca():
    with db_desde_template("orbit_meli_ads_aba", base=_test_dsn(), autocommit=True) as (conn, _):

        def corrida(total: str, cost: str):
            api = ApiFalsa().campana("C1").anuncio("MLM1")
            api.dia("C1", AYER, _metricas(cost=cost, total=total))
            api.dia("MLM1", AYER, _metricas(cost=cost, total=total))
            return ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)

        corrida("0", "10")
        corrida("500", "10")
        corrida("0", "10")

        # Tres corridas = tres hechos distintos para el mismo dia.
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_campana_obs WHERE metric_date = %s", (AYER,)
            ).fetchone()[0]
            == 3
        )
        assert conn.execute(
            "SELECT total_amount FROM v_meli_ads_campana_latest WHERE metric_date = %s", (AYER,)
        ).fetchone()[0] == Decimal("0.0000")

        # Una corrida identica a la vigente no agrega otra fila.
        corrida("0", "10")
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_campana_obs WHERE metric_date = %s", (AYER,)
            ).fetchone()[0]
            == 3
        )

    # Un dia puede tener SOLO una campana con estado y otra sin metricas.
    api_b = ApiFalsa().campana("C1").campana("C2").anuncio("MLM1")
    api_b.dia("C1", AYER, _metricas(cost="10", total="100"))
    api_b.dia("MLM1", AYER, _metricas(cost="10", total="100"))
    with db_desde_template("orbit_meli_ads_parcial", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        ingestar_meli_ads(conn, api_b, ahora=AHORA, dias=7)
        # La campana sin actividad tambien deja su cero observado del dia.
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_campana_obs WHERE metric_date = %s", (AYER,)
            ).fetchone()[0]
            == 2
        )
        assert _cuenta(conn, "meli_ads_campana_estado_obs") == 2


@_skip_db
def test_ingesta_estado_active_paused_active_y_presupuesto_240_288_240():
    with db_desde_template("orbit_meli_ads_estado_ciclo", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):

        def corrida(status: str, budget: str, cuando: dt.datetime):
            api = ApiFalsa().campana("C1", budget=budget, status=status).anuncio("MLM1")
            api.dia("C1", AYER, _metricas(cost="10", total="100"))
            api.dia("MLM1", AYER, _metricas(cost="10", total="100"))
            return ingestar_meli_ads(conn, api, ahora=cuando, dias=7)

        corrida("active", "240", AHORA)
        corrida("paused", "288", AHORA + dt.timedelta(days=1))
        corrida("active", "240", AHORA + dt.timedelta(days=2))

        foto = conn.execute(
            "SELECT status, budget FROM v_meli_ads_campana_estado_actual"
        ).fetchone()
        assert foto == ("active", Decimal("240.0000"))
        # La historia queda completa: tres fotos, la del medio con 288.
        assert conn.execute(
            "SELECT budget FROM meli_ads_campana_estado_obs ORDER BY id"
        ).fetchall() == [(Decimal("240.0000"),), (Decimal("288.0000"),), (Decimal("240.0000"),)]


@_skip_db
def test_ingesta_anuncio_ausente_y_backfill_no_vacian_la_foto():
    with db_desde_template("orbit_meli_ads_ausente", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        api = ApiFalsa().campana("C1").anuncio("MLM1").anuncio("MLM2")
        api.dia("C1", AYER, _metricas(cost="10", total="100"))
        api.dia("MLM1", AYER, _metricas(cost="5", total="50"))
        api.dia("MLM2", AYER, _metricas(cost="5", total="50"))
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        assert _cuenta(conn, "v_meli_ads_anuncio_estado_actual") == 2

        # MLM2 ya no lo devuelve MeLi (retirado): la foto vigente lo suelta.
        sin_mlm2 = ApiFalsa().campana("C1").anuncio("MLM1")
        sin_mlm2.dia("C1", AYER, _metricas(cost="10", total="100"))
        sin_mlm2.dia("MLM1", AYER, _metricas(cost="10", total="100"))
        ingestar_meli_ads(conn, sin_mlm2, ahora=AHORA + dt.timedelta(days=1), dias=7)
        assert [
            fila[0]
            for fila in conn.execute(
                "SELECT item_id FROM v_meli_ads_anuncio_estado_actual ORDER BY item_id"
            )
        ] == ["MLM1"]
        # La historia del ausente sigue ahi (sin borrar nada).
        assert _cuenta(conn, "meli_ads_anuncio_estado_obs") == 3

        # Backfill: metricas historicas con su propia fuente, sin tocar la foto.
        backfill = ApiFalsa().campana("C9").anuncio("MLM9", campaign_id="C9")
        for dias_atras in range(40, 46):
            fecha = AYER - dt.timedelta(days=dias_atras)
            backfill.dia("C9", fecha, _metricas(cost="1", total="10"))
            backfill.dia("MLM9", fecha, _metricas(cost="1", total="10"))
        resumen = ingestar_meli_ads(
            conn, backfill, ahora=AHORA + dt.timedelta(days=2), backfill_dias=60
        )
        assert resumen["source"] == "meli_ads_backfill"
        # Las 6 fechas historicas con gasto quedaron escritas; el resto de la
        # ventana son ceros observados del API.
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_campana_obs WHERE campaign_id = 'C9' AND cost > 0"
            ).fetchone()[0]
            == 6
        )
        # La foto de detalle sigue siendo la ultima corrida de detalle.
        assert [
            fila[0]
            for fila in conn.execute(
                "SELECT item_id FROM v_meli_ads_anuncio_estado_actual ORDER BY item_id"
            )
        ] == ["MLM1"]
        assert {
            fila[0]
            for fila in conn.execute("SELECT campaign_id FROM v_meli_ads_campana_estado_actual")
        } == {"C1"}


class ClientePaginasInconsistentes:
    """Primera pagina con `total=2`; la segunda ya solo conoce 1 y viene vacia."""

    def __init__(self, *, repetida: bool = False) -> None:
        self.repetida = repetida
        self.ultimo_estado: int | None = 200
        self.ultimo_retry_after: float | None = None

    def get(self, path: str, params: dict | None = None):
        params = dict(params or {})
        if path.endswith("/advertisers"):
            return {"advertisers": [{"advertiser_id": 1, "site_id": "MLM"}]}, AHORA
        if path.endswith("/campaigns/search"):
            return {
                "paging": {"total": 1},
                "results": [{"id": "C1", "metrics": _metricas(cost="0", total="0")}],
            }, AHORA
        if params.get("offset") == 0:
            return {
                "paging": {"total": 2},
                "results": [{"item_id": "MLM1", "metrics": _metricas()}],
            }, AHORA
        if self.repetida:
            return {
                "paging": {"total": 2},
                "results": [{"item_id": "MLM1", "metrics": _metricas()}],
            }, AHORA
        return {"paging": {"total": 1}, "results": []}, AHORA


@_skip_db
def test_ingesta_rechaza_paginacion_con_total_inconsistente_o_identidad_repetida():
    """Un total que baja entre paginas no es una foto: rollback y ok=false."""
    with db_desde_template("orbit_meli_ads_pag", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="inconsistente"):
            ingestar_meli_ads(conn, ClientePaginasInconsistentes(), ahora=AHORA, dias=7)
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0
        assert (
            conn.execute("SELECT ok FROM ingest_run ORDER BY id DESC LIMIT 1").fetchone()[0]
            is False
        )

    with db_desde_template("orbit_meli_ads_pag2", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="repetid"):
            ingestar_meli_ads(
                conn, ClientePaginasInconsistentes(repetida=True), ahora=AHORA, dias=7
            )
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0


class ClientePaginaSinTotal:
    """La segunda pagina no ratifica el total: la foto no se puede completar."""

    def __init__(self) -> None:
        self.ultimo_estado: int | None = 200
        self.ultimo_retry_after: float | None = None

    def get(self, path: str, params: dict | None = None):
        params = dict(params or {})
        if path.endswith("/advertisers"):
            return {"advertisers": [{"advertiser_id": 1, "site_id": "MLM"}]}, AHORA
        if path.endswith("/campaigns/search"):
            return {
                "paging": {"total": 1},
                "results": [{"id": "C1", "metrics": _metricas(cost="0", total="0")}],
            }, AHORA
        offset = params.get("offset")
        if offset == 0:
            return {
                "paging": {"total": 2},
                "results": [{"item_id": "MLM1", "metrics": _metricas()}],
            }, AHORA
        if offset == 1:
            return {"results": [{"item_id": "MLM2", "metrics": _metricas()}]}, AHORA
        return {
            "paging": {"total": 2},
            "results": [{"item_id": "MLM3", "metrics": _metricas()}],
        }, AHORA


@_skip_db
def test_ingesta_exige_total_en_cada_pagina():
    """Una pagina sin `paging.total` no puede completar la foto."""
    with db_desde_template("orbit_meli_ads_sintot", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="sin total"):
            ingestar_meli_ads(conn, ClientePaginaSinTotal(), ahora=AHORA, dias=7)
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0
        assert (
            conn.execute("SELECT ok FROM ingest_run ORDER BY id DESC LIMIT 1").fetchone()[0]
            is False
        )


@_skip_db
def test_ingesta_guarda_el_status_raw_del_api():
    """`status_raw` es la causa cruda de MeLi, no una copia de `ad_status`."""
    api = ApiFalsa().campana("C1").anuncio("MLM1", ad_status="hold", status_raw="paused_by_user")
    api.dia("C1", AYER, _metricas(cost="10", total="100"))
    api.dia("MLM1", AYER, _metricas(cost="10", total="100"))
    with db_desde_template("orbit_meli_ads_raw", base=_test_dsn(), autocommit=True) as (conn, _):
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        fila = conn.execute(
            "SELECT ad_status, status_raw FROM v_meli_ads_anuncio_estado_actual"
        ).fetchone()
        assert fila == ("hold", "paused_by_user")


@_skip_db
def test_ingesta_paginacion_truncada_es_rollback(monkeypatch):
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    api.dia("C1", AYER, _metricas(cost="10", total="100"))
    api.dia("MLM1", AYER, _metricas(cost="10", total="100"))
    with db_desde_template("orbit_meli_ads_trunc", base=_test_dsn(), autocommit=True) as (conn, _):
        with pytest.raises(FuenteMeliAdsError, match="truncada"):
            ingestar_meli_ads(conn, api, ahora=AHORA, dias=7, max_paginas=0)
        assert _cuenta(conn, "meli_ads_campana_obs") == 0
        assert (
            conn.execute("SELECT ok FROM ingest_run ORDER BY id DESC LIMIT 1").fetchone()[0]
            is False
        )


class ApiContratoReal:
    """Contrato medido en produccion (`2026-11-27`/`2026-11-26`, advertiser 103273).

    - `ads/search` con `aggregation_type=ITEM` y sin `metrics` -> HTTP 400
      `BAD_REQUEST` ("The [metrics] field is required if you request
      aggregation"). Es el bloqueo real de PR #835.
    - `campaigns/search` sin `metrics` -> HTTP 200 pero SIN `metrics`, por lo
      que `cost` queda ausente (`0` contra `875.09` en anuncios).
    - `direct_units`/`indirect_units` no existen (400); las reales son
      `direct_units_quantity`/`indirect_units_quantity`.
    """

    def __init__(self) -> None:
        self.campanas: dict[str, dict] = {}
        self.anuncios: dict[str, dict] = {}
        self.llamadas: list[tuple[str, dict]] = []
        self.ultimo_estado: int | None = 200
        self.ultimo_retry_after: float | None = None

    def campana(self, campaign_id: str) -> ApiContratoReal:
        self.campanas[campaign_id] = {"nombre": f"Campana {campaign_id}", "dias": {}}
        return self

    def anuncio(self, item_id: str, *, campaign_id="C1") -> ApiContratoReal:
        self.anuncios[item_id] = {
            "titulo": f"Publicacion {item_id}",
            "permalink": PERMALINK,
            "campaign_id": campaign_id,
            "dias": {},
        }
        return self

    def dia(self, entidad: str, fecha: dt.date, metricas: dict) -> ApiContratoReal:
        tabla = self.campanas if entidad in self.campanas else self.anuncios
        tabla[entidad]["dias"][fecha] = metricas
        return self

    def _suma(self, dias: dict, desde: str, hasta: str) -> dict:
        inicio, fin = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
        salida = {nombre: Decimal(0) for nombre in METRICAS_QUE_ACEPTA_MELI}
        for fecha, metricas in dias.items():
            if inicio <= fecha <= fin:
                for nombre in METRICAS_QUE_ACEPTA_MELI:
                    salida[nombre] += Decimal(str(metricas.get(nombre, 0)))
        return {
            nombre: (int(valor) if nombre in _ENTERAS else str(valor))
            for nombre, valor in salida.items()
        }

    @staticmethod
    def _nombres(params: dict) -> set[str]:
        return {n.strip() for n in (params.get("metrics") or "").split(",") if n.strip()}

    def get(self, path: str, params: dict | None = None):
        params = dict(params or {})
        self.llamadas.append((path, params))
        self.ultimo_estado = 200
        self.ultimo_retry_after = None
        if path.endswith("/advertisers"):
            return {"advertisers": [{"advertiser_id": 103273, "site_id": "MLM"}]}, AHORA
        nombres = self._nombres(params)
        desde, hasta = params["date_from"], params["date_to"]
        if path.endswith("/ads/search"):
            if params.get("aggregation_type") != "ITEM":
                raise AssertionError("ads/search debe pedir aggregation_type=ITEM")
            if not nombres:
                # Reproduce el cuerpo real del 400 de la API.
                self.ultimo_estado = 400
                raise ReputacionError(
                    "MeLi GET .../ads/search -> 400: The [metrics] field is required"
                    " if you request aggregation"
                )
        # `direct_units`/`indirect_units` no existen en Product Ads v2.
        if nombres & {"direct_units", "indirect_units"}:
            self.ultimo_estado = 400
            raise ReputacionError("MeLi GET -> 400: metrica inexistente")
        if path.endswith("/campaigns/search"):
            # Sin `metrics=` la API responde 200 pero no incluye metricas.
            return {
                "paging": {"total": len(self.campanas)},
                "results": [
                    {
                        "id": campaign_id,
                        "name": datos["nombre"],
                        "status": "active",
                        "metrics": self._suma(datos["dias"], desde, hasta) if nombres else None,
                    }
                    for campaign_id, datos in self.campanas.items()
                ],
            }, AHORA
        if path.endswith("/ads/search"):
            return {
                "paging": {"total": len(self.anuncios)},
                "results": [
                    {
                        "item_id": item_id,
                        "title": datos["titulo"],
                        "permalink": datos["permalink"],
                        "campaign_id": datos["campaign_id"],
                        "ad_status": "active",
                        "metrics": self._suma(datos["dias"], desde, hasta) if nombres else None,
                    }
                    for item_id, datos in self.anuncios.items()
                ],
            }, AHORA
        raise AssertionError(f"ruta inesperada: {path}")


class ClienteSiempreMismo400:
    """Todo GET responde 400: no es transitorio, jamas debe reintentarse."""

    def __init__(self) -> None:
        self.llamadas = 0
        self.ultimo_estado: int | None = None
        self.ultimo_retry_after: float | None = None

    def get(self, path: str, params: dict | None = None):
        self.llamadas += 1
        self.ultimo_estado = 400
        raise ReputacionError(f"MeLi GET {path} -> 400")


@_skip_db
def test_ingesta_envia_metrics_exactos_que_acepta_meli_y_cuadra():
    """El contrato real de MeLi: sin `metrics=` no hay datos (400 u omision)."""
    api = ApiContratoReal().campana("C1").anuncio("MLM1")
    api.dia("C1", AYER, _metricas(cost="875.09", total="2468.11", clicks=245))
    api.dia("MLM1", AYER, _metricas(cost="875.09", total="2468.11", clicks=245))
    with db_desde_template("orbit_meli_ads_contrato", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        resumen = ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        assert resumen["ok"] is True
        # Cost real de campana, no el cero que devuelve sin `metrics=`.
        assert conn.execute(
            "SELECT cost FROM meli_ads_campana_obs WHERE metric_date = %s", (AYER,)
        ).fetchone()[0] == Decimal("875.0900")
        # `direct_units` (columna) se lee de `direct_units_quantity` (API).
        assert conn.execute(
            "SELECT direct_units, indirect_units FROM meli_ads_anuncio_obs WHERE metric_date = %s",
            (AYER,),
        ).fetchone() == (0, 0)

    # Toda peticion de busqueda lleva el conjunto exacto, sin nombres invalidos.
    for ruta, params in api.llamadas:
        if not ruta.endswith("/search"):
            continue
        nombres = ApiContratoReal._nombres(params)
        assert nombres >= METRICAS_QUE_ACEPTA_MELI, (ruta, nombres)
        assert not nombres & {"direct_units", "indirect_units"}, ruta


def test_fuente_envia_las_metricas_reales_en_ambas_rutas():
    """`campanas()` y `anuncios()` piden `metrics=` con los nombres reales."""
    api = ApiContratoReal().campana("C1").anuncio("MLM1")
    fuente = FuenteMeliAds(api)
    fuente.campanas(AYER, AYER)
    fuente.anuncios(AYER, AYER)
    rutas = {ruta: params for ruta, params in api.llamadas if ruta.endswith("/search")}
    assert any(ruta.endswith("/campaigns/search") for ruta in rutas)
    assert any(ruta.endswith("/ads/search") for ruta in rutas)
    for ruta, params in rutas.items():
        assert ApiContratoReal._nombres(params) == METRICAS_QUE_ACEPTA_MELI, ruta


@_skip_db
def test_un_400_no_se_reintenta_y_no_escribe_nada():
    """400 es no transitorio: un solo intento, cero esperas, rollback."""
    cliente = ClienteSiempreMismo400()
    with db_desde_template("orbit_meli_ads_400", base=_test_dsn(), autocommit=True) as (conn, _):
        dormido: list[float] = []
        with pytest.raises(FuenteMeliAdsError, match="400"):
            ingestar_meli_ads(conn, cliente, ahora=AHORA, dias=7, dormir=dormido.append)
        assert cliente.llamadas == 1
        assert dormido == []
        assert _cuenta(conn, "meli_ads_campana_obs") == 0
        assert _cuenta(conn, "meli_ads_anuncio_obs") == 0
        assert (
            conn.execute("SELECT ok FROM ingest_run ORDER BY id DESC LIMIT 1").fetchone()[0]
            is False
        )


def test_cli_sin_dsn_sale_2(monkeypatch, capsys):
    from app.meli_ads import ingesta

    monkeypatch.delenv("ORBIT_DSN_INGEST", raising=False)
    assert ingesta.main(["--dias", "7"]) == 2
    assert "ORBIT_DSN_INGEST" in capsys.readouterr().err


def test_migraciones_no_definen_tablas_de_otros_duenos():
    """El subsistema es propio: no escribe en ads_metric_observation ni apply_queue."""
    raiz = Path(__file__).resolve().parent.parent
    texto = (raiz / "migrations" / "0106_meli_ads_01.sql").read_text(encoding="utf-8").lower()
    for tabla in ("ads_metric_observation", "apply_queue", "decision"):
        assert f"insert into {tabla}" not in texto
