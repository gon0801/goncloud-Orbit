"""PROMOCIONES 01 P2: el motor aprende precio de lista y precio de venta.

Pruebas por la entrada real de cada flujo:

- `correr(...)` con la mitad del catalogo en promocion: todas las de esas
  publicaciones salen `no_evaluado(en_promocion)`, la compuerta no retiene
  por `movimiento_masivo` y no nace ninguna fila en `precio_cambio`.
- `aplicar(...)` con `estado_vivo.en_promocion=True`: `saltado("en_promocion")`,
  sin fila y sin escritura.
- `cerrar_por_observacion(...)` compara contra el precio de LISTA: una
  promocion que arranca entre el cambio y la observacion confirma el cambio;
  si el cambio no se aplico y la promocion coincide con el precio pedido, no
  lo confirma.
- `cerrar_huerfanas(...)` con promocion activa compara contra el precio de
  lista.
- `revertir_lote(...)` confirma el cambio original por precio de lista y la
  reversa queda `saltado("en_promocion")`, sin escribir.
- Los dos adaptadores marcan `en_promocion` desde sus observaciones (MeLi
  `precio_original`, Amazon `descuento_estado`) y Amazon incluye ventanas
  programadas.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_precio_corrida import (
    SETTINGS,
    _cadena,
    _db,
    _listing_obs,
    ahora_db,
)
from test_precio_write import (
    HOY_CIERRE,
    _db59,
    _enviado_abierto,
    _observacion,
    _sellar_enviado_sql,
    _semilla_cambio,
    _semilla_cierre,
    rol,
)
from test_schema import _postgres_obligatorio_ausente

from app.precio.cambios import (
    aplicar,
    cerrar_huerfanas,
    cerrar_por_observacion,
    planear_reversa,
    revertir_lote,
)
from app.precio.config import leer_config
from app.precio.puerto import (
    Acuse,
    EstadoVivo,
    MetaGoal,
    Miembro,
    UnidadPrecio,
)
from app.precio.reversas import SeleccionPorCambios
from app.precio.tipos import Importe
from app.precio_mercado_base import lectura_en_promocion, lectura_error
from app.spapi.precio_mercado import MercadoAmazon

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


class _MercadoPromo:
    """Mercado falso del puerto: el flag llega por `Lectura`/`EstadoVivo`."""

    clave = "amazon_mx"
    moneda = "MXN"
    grupo_tasa = "spapi"
    filtra_catalogo = False

    def __init__(self, *, en_promocion=(), vivo="100.00", lista=None):
        self._promo = set(en_promocion)
        self._vivo = Importe(Decimal(vivo), "MXN")
        self._lista = Importe(Decimal(lista), "MXN") if lista is not None else None
        self.escrituras: list = []

    def catalogo(self, conn, *, hoy):
        return ()

    def unidades(self, conn, listing_ids):
        return MercadoAmazon("amazon_mx").unidades(conn, listing_ids)

    def insumos(self, conn, unidades, *, hoy, ahora, config, metas):
        lecturas = {}
        for unidad in unidades:
            if unidad.listing_id in self._promo:
                lecturas[unidad.listing_id] = lectura_en_promocion(
                    "en_promocion", "sembrada en promocion"
                )
            else:
                lecturas[unidad.listing_id] = lectura_error(
                    "precio_sin_observar", "sembrada sin observacion"
                )
        return lecturas

    def observado(self, conn, unidad, *, despues_de, hasta):
        return None

    def validar_destino(self, unidad) -> None:
        return None

    def estado_vivo(self, unidad: UnidadPrecio) -> EstadoVivo:
        if unidad.listing_id in self._promo:
            return EstadoVivo(precio=self._vivo, precio_lista=self._lista, en_promocion=True)
        return EstadoVivo(precio=self._vivo, precio_lista=self._lista, en_promocion=False)

    def escribir(self, unidad, precio) -> Acuse:
        self.escrituras.append((unidad.listing_id, precio.valor))
        return Acuse(aceptada=True, codigo=None, cuerpo={"falso": True})

    def cerrar(self) -> None:
        return None


# ---------------------------------------------------------------------------
# correr: la publicacion en promocion no se decide ni escribe
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_correr_con_mitad_del_catalogo_en_promocion_no_decide_ni_escribe():
    """`correr(...)`: 0 subir/bajar en promocion, compuerta sin movimiento
    masivo y 0 filas nuevas en `precio_cambio`."""
    with _db() as (conn, _dsn):
        promos = set()
        for i in range(4):
            datos = _cadena(conn, sku=f"SKU-P2P-{i}", ext=f"B0P2P{i:06d}", mode="shadow")
            promos.add(datos["listing"])
        for i in range(4):
            _cadena(conn, sku=f"SKU-P2N-{i}", ext=f"B0P2N{i:06d}", mode="shadow")
        mercado = _MercadoPromo(en_promocion=promos)

        from app.precio.corrida import correr

        res = correr(conn, mercado, owner="test-p2")

        assert res.decisiones == 8
        assert res.retenidas == 0
        assert res.errores == ()
        filas = {
            fila[0]: (fila[1], fila[2])
            for fila in conn.execute(
                "SELECT listing_id, resultado, motivo FROM precio_decision"
            ).fetchall()
        }
        for lid in promos:
            assert filas[lid] == ("no_evaluado", "en_promocion")
        assert conn.execute("SELECT count(*) FROM precio_cambio").fetchone()[0] == 0
        assert conn.execute("SELECT estado FROM precio_corrida").fetchone()[0] == "cerrada"
        assert (
            conn.execute(
                "SELECT count(*) FROM precio_compuerta_medicion WHERE causa = 'movimiento_masivo'"
            ).fetchone()[0]
            == 0
        )


@_skip_sin_pg
def test_la_linea_base_de_la_compuerta_excluye_en_promocion():
    """`_SQL_MEDIR_PREVIA` excluye `no_evaluado(en_promocion)` de la base."""
    from app.precio.compuerta_io import _SQL_MEDIR_PREVIA

    with _db() as (conn, _dsn):
        datos = _cadena(conn, sku="SKU-P2M-1", ext="B0P2M00001", mode="shadow")
        hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
        ayer = hoy - timedelta(days=1)
        conn.execute("ALTER TABLE precio_decision DISABLE TRIGGER precio_decision_fecha_utc")
        conn.execute("ALTER TABLE precio_decision DISABLE TRIGGER precio_decision_coherente")
        try:
            for dia, motivo in (
                (ayer, "en_promocion"),
                (ayer - timedelta(days=1), "costo_ausente"),
            ):
                conn.execute(
                    "INSERT INTO precio_decision (listing_id, platform, resultado, motivo,"
                    " product_id, canal, m_actual, goal, p_actual, p_actual_currency,"
                    " p_objetivo, p_objetivo_currency, p_aplicado, p_aplicado_currency,"
                    " i_valor, i_currency, c_valor, c_currency, f_valor, f_currency,"
                    " l_valor, l_currency, r_valor, r_currency, l_origen, mode, decision_date)"
                    " VALUES (%s, 'amazon_mx', 'no_evaluado', %s, %s, NULL, NULL, 0.30,"
                    " 100, 'MXN', 110, 'MXN', 110, 'MXN', 10, 'MXN', 20, 'MXN',"
                    " 12, 'MXN', 5, 'MXN', 8, 'MXN', 'politica', 'shadow', %s)",
                    (datos["listing"], motivo, datos["producto"], dia),
                )
        finally:
            conn.execute("ALTER TABLE precio_decision ENABLE TRIGGER precio_decision_fecha_utc")
            conn.execute("ALTER TABLE precio_decision ENABLE TRIGGER precio_decision_coherente")
        previas = conn.execute(_SQL_MEDIR_PREVIA, ("amazon_mx", hoy, [datos["listing"]])).fetchall()
        assert [fila[2] for fila in previas] == ["costo_ausente"]


# ---------------------------------------------------------------------------
# aplicar: estado_vivo en promocion no crea fila ni escribe
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_aplicar_con_promocion_salta_sin_fila_ni_escritura():
    with _db59() as conn:
        lid, dec = _semilla_cambio(conn)
        mercado = _MercadoPromo(en_promocion={lid})
        with rol(conn):
            res = aplicar(conn, mercado, dec, ahora=datetime(2026, 9, 18, 13, tzinfo=UTC))
        assert res.estado == "saltado"
        assert res.motivo == "en_promocion"
        assert res.id_cambio is None
        assert mercado.escrituras == []
        assert conn.execute("SELECT count(*) FROM precio_cambio").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# cerrar_por_observacion: se compara contra el precio de lista
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_cierre_confirma_por_precio_de_lista_si_arranco_una_promocion():
    """La promocion rebaja el precio de venta; el de lista sigue siendo el
    cambio pedido y lo confirma."""
    with _db59() as conn:
        _lid, cid = _semilla_cierre(conn, asin="B0P2C001", sku="SKU-P2C1")
        _observacion(conn, asin="B0P2C001", fecha="2026-09-18", precio="90.00", lista="110.00")
        with rol(conn):
            cuenta = cerrar_por_observacion(conn, _vitrina_mx(), HOY_CIERRE)
        assert cuenta == {"confirmado": 1, "no_confirmado": 0, "sin_efecto": 0, "intactos": 0}
        assert (
            conn.execute("SELECT estado FROM precio_cambio WHERE id = %s", (cid,)).fetchone()[0]
            == "confirmado"
        )


@_skip_sin_pg
def test_cierre_no_confirma_si_la_promocion_coincide_con_el_precio_pedido():
    """El cambio no se aplico: la venta con descuento iguala el precio pedido,
    pero el precio de lista sigue en el anterior y no confirma."""
    with _db59() as conn:
        _lid, cid = _semilla_cierre(conn, asin="B0P2C002", sku="SKU-P2C2")
        _observacion(conn, asin="B0P2C002", fecha="2026-09-18", precio="110.00", lista="100.00")
        with rol(conn):
            cuenta = cerrar_por_observacion(conn, _vitrina_mx(), HOY_CIERRE)
        assert cuenta == {"confirmado": 0, "no_confirmado": 1, "sin_efecto": 0, "intactos": 0}
        assert (
            conn.execute("SELECT estado FROM precio_cambio WHERE id = %s", (cid,)).fetchone()[0]
            == "no_confirmado"
        )


@_skip_sin_pg
def test_cierre_amazon_sin_lectura_de_listings_queda_intacto():
    """Sin lectura de Listings en la ventana no se puede afirmar que no entro."""
    with _db59() as conn:
        _lid, cid = _semilla_cierre(conn, asin="B0P2C003", sku="SKU-P2C3")
        conn.execute(
            "INSERT INTO spapi_price_observation (asin, platform, metric_date, observed_at,"
            " own_listing_price, own_listing_currency)"
            " VALUES ('B0P2C003', 'amazon_mx', '2026-09-18', '2026-09-18T12:00:00+00',"
            " 111.00, 'MXN')"
        )
        with rol(conn):
            cuenta = cerrar_por_observacion(conn, _vitrina_mx(), HOY_CIERRE)
        assert cuenta == {"confirmado": 0, "no_confirmado": 0, "sin_efecto": 0, "intactos": 1}
        assert (
            conn.execute("SELECT estado FROM precio_cambio WHERE id = %s", (cid,)).fetchone()[0]
            == "enviado"
        )


def _vitrina_mx() -> MercadoAmazon:
    return MercadoAmazon("amazon_mx")


# ---------------------------------------------------------------------------
# cerrar_huerfanas: promocion activa compara contra el precio de lista
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_cerrar_huerfanas_con_promocion_compara_contra_el_precio_de_lista():
    with _db59() as conn:
        lid, dec = _semilla_cambio(conn)
        cid = conn.execute(
            "INSERT INTO precio_cambio (decision_id, listing_id, platform, precio_antes,"
            " precio_antes_currency, precio_despues, precio_despues_currency, aplicado,"
            " estado, enviado_at)"
            " VALUES (%s, %s, 'amazon_mx', 100.00, 'MXN', 110.00, 'MXN', true,"
            " 'pendiente', now() - interval '1 day') RETURNING id",
            (dec, lid),
        ).fetchone()[0]
        mercado = _MercadoPromo(en_promocion={lid}, vivo="90.00", lista="110.00")
        with rol(conn):
            assert cerrar_huerfanas(conn, mercado) == 1
        fila = conn.execute(
            "SELECT estado, confirmado_por FROM precio_cambio WHERE id = %s", (cid,)
        ).fetchone()
        assert fila == ("confirmado", "lectura_viva")
        assert mercado.escrituras == []


# ---------------------------------------------------------------------------
# revertir_lote: confirma el original por lista y la reversa no escribe
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_revertir_lote_con_promocion_confirma_y_no_revierte():
    with _db59() as conn:
        lid, dec = _semilla_cambio(conn)
        cid = _enviado_abierto(conn, dec, lid)
        _sellar_enviado_sql(conn, cid)
        mercado = _MercadoPromo(en_promocion={lid}, vivo="90.00", lista="110.00")
        plan = planear_reversa(conn, mercado, SeleccionPorCambios((cid,)))
        with rol(conn):
            resultados = revertir_lote(
                conn,
                mercado,
                plan,
                huella=plan.huella,
                go_literal="si",
                owner="test-p2",
            )
        assert len(resultados) == 1
        _cid, res = resultados[0]
        assert res.estado == "saltado"
        assert res.motivo == "en_promocion"
        fila = conn.execute(
            "SELECT estado, confirmado_por FROM precio_cambio WHERE id = %s", (cid,)
        ).fetchone()
        assert fila == ("confirmado", "lectura_viva")
        assert conn.execute("SELECT count(*) FROM precio_cambio").fetchone()[0] == 1
        assert mercado.escrituras == []


# ---------------------------------------------------------------------------
# adaptadores: la observacion del dia trae la promocion
# ---------------------------------------------------------------------------


@_skip_sin_pg
def test_insumos_amazon_marca_promocion_vigente_o_futuro_y_programada():
    with _db() as (conn, _dsn):
        con_promo = _cadena(conn, sku="SKU-P2A-1", ext="B0P2A00001", mode="shadow")
        sin_promo = _cadena(conn, sku="SKU-P2A-2", ext="B0P2A00002", mode="shadow")
        hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
        _listing_obs(
            conn,
            sku=con_promo["sku"],
            descuento_estado="vigente_o_futuro",
            dia=hoy,
        )
        _listing_obs(conn, sku=sin_promo["sku"], descuento_estado="ninguno", dia=hoy)
        mercado = MercadoAmazon("amazon_mx")
        unidades = mercado.unidades(conn, [con_promo["listing"], sin_promo["listing"]])
        ahora = ahora_db(conn)
        metas = {
            lid: MetaGoal(
                goal=Decimal("0.30"), mode="shadow", goal_vigente_desde=hoy - timedelta(days=30)
            )
            for lid in unidades
        }
        lecturas = mercado.insumos(
            conn,
            tuple(unidades.values()),
            hoy=hoy,
            ahora=ahora,
            config=leer_config(SETTINGS),
            metas=metas,
        )
        assert lecturas[con_promo["listing"]].en_promocion is True
        assert lecturas[con_promo["listing"]].motivo == "en_promocion"
        assert lecturas[sin_promo["listing"]].en_promocion is False


@_skip_sin_pg
def test_estado_vivo_amazon_incluye_ventana_programada():
    from test_precio_corrida import _mercado, _RedFalsa

    manana = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    pasado = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    red = _RedFalsa(
        precio_vivo="100.00",
        listing_our_price="110.00",
        listing_descuento=[
            {"schedule": [{"start_at": manana, "end_at": pasado, "value_with_tax": "90.00"}]}
        ],
    )
    mercado = _mercado(red)
    unidad = UnidadPrecio(
        listing_id=1,
        plataforma="amazon_mx",
        externo="B0P2V00001",
        canal=None,
        producto_ancla=1,
        miembros=(Miembro(1, "SKU-P2V1", None),),
    )
    estado = mercado.estado_vivo(unidad)
    assert estado.precio == Importe(Decimal("100.00"), "MXN")
    assert estado.precio_lista == Importe(Decimal("110.00"), "MXN")
    assert estado.en_promocion is True


@_skip_sin_pg
def test_estado_vivo_amazon_solo_vencidos_no_es_promocion():
    from test_precio_corrida import _mercado, _RedFalsa

    ayer = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    anteayer = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    red = _RedFalsa(
        precio_vivo="100.00",
        listing_descuento=[
            {"schedule": [{"start_at": ayer, "end_at": anteayer, "value_with_tax": "90.00"}]}
        ],
    )
    mercado = _mercado(red)
    unidad = UnidadPrecio(
        listing_id=1,
        plataforma="amazon_mx",
        externo="B0P2V00002",
        canal=None,
        producto_ancla=1,
        miembros=(Miembro(1, "SKU-P2V2", None),),
    )
    assert mercado.estado_vivo(unidad).en_promocion is False


@_skip_sin_pg
def test_insumos_meli_marca_promocion_desde_precio_original():
    import test_precio02_escenario_meli as m3
    from test_precio02_mercado_meli import HOY, NOW, _configuracion
    from test_precio02_mercado_meli import _db as _db_meli

    from app.meli.precio_mercado import MercadoMeli
    from app.precio.puerto import Miembro

    with _db_meli() as conn:
        pa = m3._producto(conn, "SKU-P2M-A")
        pb = m3._producto(conn, "SKU-P2M-B")
        con_promo = m3._publicacion(conn, "MLM-P2-1", [("SKU-P2M-A", pa)], observado=NOW)
        sin_promo = m3._publicacion(conn, "MLM-P2-2", [("SKU-P2M-B", pb)], observado=NOW)
        _configuracion(conn)
        conn.execute(
            "INSERT INTO meli_publicacion_observation"
            " (item_id, metric_date, observed_at, estado, precio, moneda, stock,"
            " tipo_publicacion, variantes, precio_original, precio_original_estado)"
            " VALUES ('MLM-P2-1', %s, %s, 'active', 900.00, 'MXN', 3, 'gold_pro', '[]',"
            " 1000.00, 'con_original')",
            (HOY, NOW + timedelta(minutes=1)),
        )
        mercado = MercadoMeli("meli")
        unidades = (
            UnidadPrecio(
                con_promo, "meli", "MLM-P2-1", None, pa, (Miembro(pa, "SKU-P2M-A", None),)
            ),
            UnidadPrecio(
                sin_promo, "meli", "MLM-P2-2", None, pb, (Miembro(pb, "SKU-P2M-B", None),)
            ),
        )
        metas = {
            u.listing_id: MetaGoal(
                goal=Decimal("0.30"), mode="shadow", goal_vigente_desde=HOY - timedelta(days=30)
            )
            for u in unidades
        }
        lecturas = mercado.insumos(
            conn,
            unidades,
            hoy=HOY,
            ahora=NOW,
            config=leer_config(SETTINGS),
            metas=metas,
        )
        assert lecturas[con_promo].en_promocion is True
        assert lecturas[con_promo].motivo == "en_promocion"
        assert lecturas[sin_promo].en_promocion is False
