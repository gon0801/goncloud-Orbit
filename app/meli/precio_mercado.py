"""MercadoMeli (REPRICING 02 M.4): el adaptador MeLi del puerto `Mercado`.

Espejo de `app.spapi.precio_mercado.MercadoAmazon` con fuentes MeLi:
catalogo de `meli_publicacion_observation` (activa canonica G27), cuenta
de `leer_cuenta` (la fila trae la del miembro que manda, M.3), historia
con estados/stock/visitas de la publicacion, cotizacion por
`CotizadorMeli`, vivo por GET y escritura por `MeliWriteClient`.

Todo lo que la plataforma aporta vive aqui: SQL MeLi, `partir_fees_meli`
para los fees, `_disponibilidad_meli`, `_detalle_fee_meli` (los nodos
MeLi no traen tax/included). Lo compartido (cambios, historial, ventas,
oferta-para-cotizar, tipos `Lectura`/`MetaGoal`) vive en `app/precio/` y
se importa: este modulo jamas importa `app.spapi.*` (candado M.4:
`test_meli_no_importa_spapi`).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg

from app.estimacion_reader import leer_cuenta
from app.estimacion_venta import DetalleFee
from app.meli.client import ReputacionError
from app.meli.estimacion import partir_fees_meli
from app.precio import puerto
from app.precio.cambios import PublicacionSinSku
from app.precio.config import ConfigPrecio
from app.precio.fuentes import _SIN_CACHE_LEDGER, ledger_cubierto_hasta, ventas_unidad
from app.precio.puerto import Lectura, MetaGoal
from app.precio.tipos import Fees, Importe, ObservacionPricing
from app.precio_mercado_base import (
    construir_lectura_unidad,
    detalle_fee_desde_dict,
    disponibilidad_estricta,
    lectura_en_promocion,
    lectura_error,
    leer_trafico_min_y_rachas,
)
from app.promos.modelo import estado_desde_meli
from app.redaction import install_scrub_filter

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

__all__ = ["MercadoMeli", "Mercado", "historia_meli_unidad"]

_VENTANA_HISTORIA_DIAS = 75

_SQL_CATALOGO = (
    "SELECT l.id, l.seller_sku, l.product_id, l.external_id,"
    " o.precio, o.moneda, (o.observed_at AT TIME ZONE 'UTC')::date"
    " FROM listing l"
    " JOIN (SELECT DISTINCT ON (item_id) item_id, estado, precio, moneda, observed_at"
    " FROM meli_publicacion_observation"
    " ORDER BY item_id, observed_at DESC, id DESC) o"
    " ON o.item_id = l.external_id"
    " WHERE l.platform = 'meli' AND o.estado = 'active'"
)

_SQL_MIEMBROS = (
    "SELECT listing_id, seller_sku, product_id, variante_ext FROM listing_miembro"
    " WHERE listing_id = ANY(%s) AND platform = 'meli' AND activo"
    " ORDER BY listing_id, seller_sku"
)


def _unidades(conn, filas_listing) -> dict[int, puerto.UnidadPrecio]:
    """listing + listing_miembro activos (la consulta de `_SQL_MIEMBROS`).

    `filas_listing` son `(listing_id, external_id, product_id)` de esta
    plataforma. La usan `catalogo` y `unidades`: una sola consulta de miembros.
    Un listing sin miembros activos sale con la tupla vacia (la decision lo
    trata como `sin_miembros_activos`); no se inventa un miembro falso.
    """
    if not filas_listing:
        return {}
    por_lid: dict[int, list[puerto.Miembro]] = {}
    for lid, sku, pid, variante in conn.execute(
        _SQL_MIEMBROS, ([f[0] for f in filas_listing],)
    ).fetchall():
        por_lid.setdefault(lid, []).append(puerto.Miembro(pid, str(sku), variante))
    return {
        lid: puerto.UnidadPrecio(
            listing_id=lid,
            plataforma="meli",
            externo=externo,
            canal=None,
            producto_ancla=producto,
            miembros=tuple(por_lid.get(lid, [])),
        )
        for lid, externo, producto in filas_listing
    }


def _detalle_fee_meli(nodo: dict) -> DetalleFee:
    """Nodo MeLi (`fee_type`/`final_fee`, sin tax) a `DetalleFee`."""
    return detalle_fee_desde_dict(nodo, con_hijos=False)


def _disponibilidad_meli(estados: list[str], stocks: list) -> str:
    """Disponibilidad del dia desde estados y stocks observados."""
    return disponibilidad_estricta([e == "active" for e in estados], stocks, solo_estado=False)


def historia_meli_unidad(
    conn: psycopg.Connection,
    unidad: puerto.UnidadPrecio,
    hoy: date,
    *,
    cubierto_hasta: object = _SIN_CACHE_LEDGER,
) -> puerto.HistoriaUnidad:
    """Historia de 75 dias de la unidad MeLi (para `elegir_senal`).

    Ventas y cobertura salen del lector compartido `ventas_unidad`
    (misma fuente que Amazon); estados, stocks y visitas (D10: sirven
    como trafico) de `meli_publicacion_observation`. Sin buy box ni
    clics: MeLi no los da.
    """
    platform = unidad.plataforma
    desde = hoy - timedelta(days=_VENTANA_HISTORIA_DIAS)
    ventas = ventas_unidad(
        conn,
        listing_id=unidad.listing_id,
        producto_ancla=unidad.producto_ancla,
        platform=platform,
        desde=desde,
        hoy=hoy,
        cubierto_hasta=cubierto_hasta,
    )
    estados: dict = {}
    stocks: dict = {}
    visitas: dict = {}
    for dia, estado, stock, visita in conn.execute(
        "SELECT metric_date, estado, stock, visitas FROM meli_publicacion_observation"
        " WHERE item_id = %s AND metric_date BETWEEN %s AND %s"
        " ORDER BY observed_at, id",
        (unidad.externo, desde, hoy),
    ).fetchall():
        estados.setdefault(dia, []).append(estado)
        stocks.setdefault(dia, []).append(stock)
        if visita is not None:
            visitas[dia] = visita
    dias = []
    for dia in sorted(set(ventas.dias) | set(estados) | set(stocks) | set(visitas)):
        dias.append(
            puerto.DiaUnidad(
                dia=dia,
                unidades=ventas.dias.get(dia, 0),
                disponibilidad=_disponibilidad_meli(estados.get(dia, []), stocks.get(dia, [])),
                exposiciones=visitas.get(dia),
                clics=None,
                buy_box_propia=None,
            )
        )
    return puerto.HistoriaUnidad(
        dias=tuple(dias),
        primera_venta=ventas.primera_venta,
        sin_atribuir=ventas.sin_atribuir,
        ledger_cubierto_hasta=ventas.ledger_cubierto_hasta,
    )


def _cotizacion_de_arbol_meli(
    precio: Importe, total: Decimal, detalles: tuple[DetalleFee, ...], estimada_en
) -> puerto.Cotizacion:
    """`Cotizacion` desde un arbol MeLi ya validado (suma + partido).

    La evidencia viaja completa (ARREGLOS 03 P-G): la fecha de la fuente
    (`estimada_en`, la original de la fila o del cotizador; `now()` jamas
    reemplaza una fecha vieja para aparentar frescura) y el arbol entero en
    `Fees.detalle`. Sin fecha o sin desglose no hay exito: error explicito y
    `_persistir_cotizacion` escribe `error`, nunca un `success` sin evidencia.
    """
    if estimada_en is None or not detalles:
        return puerto.Cotizacion(
            precio=precio,
            fees=None,
            estimada_en=None,
            error_code="fee_error:fee_sin_evidencia",
        )
    suma = sum((d.final_fee for d in detalles), Decimal(0))
    if suma != total:
        return puerto.Cotizacion(
            precio=precio,
            fees=None,
            estimada_en=None,
            error_code="fee_error:fee_no_concilia",
        )
    partido = partir_fees_meli(detalles, total)
    if isinstance(partido, str):
        return puerto.Cotizacion(precio=precio, fees=None, estimada_en=None, error_code=partido)
    variable, fijo = partido
    return puerto.Cotizacion(
        precio=precio,
        fees=Fees(
            total=Importe(total, precio.moneda),
            variable=Importe(variable, precio.moneda),
            fijo=Importe(fijo, precio.moneda),
            impuesto_pendiente=False,
            detalle=detalles,
        ),
        estimada_en=estimada_en,
        error_code=None,
    )


class MercadoMeli:
    """`puerto.Mercado` sobre MeLi: mismo protocolo, fuentes MeLi."""

    clave: str
    moneda: str
    grupo_tasa = "meli"
    filtra_catalogo = False

    def __init__(
        self,
        clave: str,
        *,
        lector=None,
        escritor=None,
        fees=None,
        limitador=None,
    ) -> None:
        if clave != "meli":
            raise ValueError(f"clave de mercado MeLi invalida: {clave!r}")
        self.clave = clave
        self.moneda = "MXN"
        self._lector = lector
        self._escritor = escritor
        self._fees = fees
        self._limitador = limitador
        self._ruta_error: str | None = None

    def _exigir_clientes(self) -> None:
        if self._lector is None or self._escritor is None or self._fees is None:
            raise RuntimeError("mercado sin clientes: vitrina de solo lectura")

    def _exigir_lector(self) -> None:
        """B1: `estado_vivo` solo necesita el lector (la vitrina lo tiene)."""
        if self._lector is None:
            raise RuntimeError("mercado sin clientes: vitrina de solo lectura")

    def validar_destino(self, unidad: puerto.UnidadPrecio) -> None:
        """El PUT exige item MeLi (la ruta no lleva SKU)."""
        if not unidad.externo:
            raise PublicacionSinSku(f"listing_sin_item: listing {unidad.listing_id}")

    def catalogo(self, conn, hoy: date) -> tuple[puerto.UnidadActiva, ...]:
        """Activa canonica de MeLi (G27): ultima obs `active` por item.

        INNER a proposito (difiere de Amazon): M.1 crea listing+obs en
        una transaccion por item, asi que huerfanas no existen; una obs
        sin listing es corrupcion y no debe fluir con `unidad=None`.
        """
        filas = conn.execute(_SQL_CATALOGO).fetchall()
        if not filas:
            return ()
        unidades = _unidades(conn, [(f[0], f[3], f[2]) for f in filas])
        activas = []
        for lid, ancla, _producto, _externo, _precio, _moneda, observado_en in filas:
            activas.append(
                puerto.UnidadActiva(
                    unidad=unidades[lid],
                    seller_sku=str(ancla),
                    precio=None,
                    dias_sin_reportar=(hoy - observado_en).days,
                )
            )
        return tuple(activas)

    def unidades(self, conn, listing_ids: Sequence[int]) -> Mapping[int, puerto.UnidadPrecio]:
        """La unidad de cada listing de MeLi, por lote, con sus miembros reales.

        Una sola consulta de miembros para todo el lote (`_SQL_MIEMBROS`). Un
        listing que no existe o no es de `meli` no viene en el mapa.
        """
        ids = list(dict.fromkeys(listing_ids))
        if not ids:
            return {}
        filas = conn.execute(
            "SELECT id, external_id, product_id FROM listing"
            " WHERE id = ANY(%s) AND platform = 'meli'",
            (ids,),
        ).fetchall()
        return _unidades(conn, filas)

    def insumos(
        self,
        conn,
        unidades: Sequence[puerto.UnidadPrecio],
        *,
        hoy: date,
        ahora: datetime,
        config: ConfigPrecio,
        metas: Mapping[int, MetaGoal],
    ) -> Mapping[int, Lectura]:
        """La entrada del dia de cada unidad, por `listing_id` (por lote).

        Espejo de Amazon: nunca levanta por un dato faltante (el fallo
        viaja en la Lectura). Antes de la cuenta: variante sin mapear
        (`variante_sin_mapear` con el SKU) o unidad sin miembros
        (`sin_miembros_activos`).
        """
        por_listing = list(dict.fromkeys(u.listing_id for u in unidades))
        trafico_min, racha_por_lid = leer_trafico_min_y_rachas(conn, self.clave, por_listing, hoy)
        obs_por_item = {
            fila[0]: fila
            for fila in conn.execute(
                "SELECT DISTINCT ON (item_id) item_id, precio, moneda, observed_at,"
                " precio_original, precio_original_estado"
                " FROM meli_publicacion_observation"
                " WHERE item_id = ANY(%s) AND metric_date = %s AND precio IS NOT NULL"
                " ORDER BY item_id, observed_at DESC, id DESC",
                ([u.externo for u in unidades], hoy),
            ).fetchall()
        }
        cubierto_lote = ledger_cubierto_hasta(conn, self.clave)
        # PROMOCIONES 02 B2: una oferta vigente en la ultima corrida `ok` de
        # `promos_meli` del dia tambien frena, ademas de `precio_original_estado`.
        # La corrida y sus ofertas comparten el `ahora` del motor (nunca now()):
        # los repasos de la tarde no frenan un relampago que ya termino.
        en_promo_por_externo = self._ofertas_vigentes_del_dia(
            conn, [u.externo for u in unidades], hoy=hoy, ahora=ahora
        )
        lecturas: dict[int, Lectura] = {}
        for unidad in unidades:
            meta = metas[unidad.listing_id]
            # PROMOCIONES 01 P2: con `original_price` legible (o ilegible) la
            # publicacion esta en promocion: no se decide ni se escribe sobre
            # el precio promocional (C2/C3 del diseno).
            estado_lista = (
                obs_por_item[unidad.externo][5] if unidad.externo in obs_por_item else None
            )
            if estado_lista in ("con_original", "ilegible"):
                lecturas[unidad.listing_id] = lectura_en_promocion(
                    "en_promocion", f"publicacion con precio de lista ({estado_lista})"
                )
                continue
            if unidad.externo in en_promo_por_externo:
                lecturas[unidad.listing_id] = lectura_en_promocion(
                    "en_promocion", "oferta vigente en la lectura de promociones del dia"
                )
                continue
            sin_mapear = [m.seller_sku for m in unidad.miembros if m.product_id is None]
            if sin_mapear:
                lecturas[unidad.listing_id] = lectura_error(
                    "variante_sin_mapear",
                    f"variantes sin mapear: {', '.join(sorted(sin_mapear))}",
                )
                continue
            if not unidad.miembros:
                lecturas[unidad.listing_id] = lectura_error(
                    "sin_miembros_activos", "listing sin miembros activos"
                )
                continue
            try:
                cuenta = leer_cuenta(conn, unidad.listing_id, as_of=ahora)
            except ValueError as exc:
                lecturas[unidad.listing_id] = lectura_error("escenario_incoherente", str(exc))
                continue
            try:
                lecturas[unidad.listing_id] = self._lectura_unidad(
                    conn,
                    unidad,
                    meta,
                    cuenta,
                    hoy=hoy,
                    ahora=ahora,
                    config=config,
                    obs_por_item=obs_por_item,
                    racha_por_lid=racha_por_lid,
                    trafico_min=trafico_min,
                    cubierto_hasta=cubierto_lote,
                )
            except psycopg.Error:
                raise
            except Exception as exc:  # B1: una publicacion no tumba al lote
                lecturas[unidad.listing_id] = lectura_error("escenario_incoherente", str(exc))
        return lecturas

    def _ofertas_vigentes_del_dia(
        self,
        conn: psycopg.Connection,
        externos: Sequence[str],
        *,
        hoy: date,
        ahora: datetime,
    ) -> set[str]:
        """B2: externos con una oferta `activa`/`pendiente` sin terminar hoy.

        La corrida es la ultima `promos_meli` `ok` del dia con
        `finished_at <= ahora`. Las ofertas se agrupan por oferta, espejo de
        `fusionar()`: cada oferta de MeLi tiene dos filas (`por_promocion` con
        `fin` y `por_publicacion` con `fin = NULL`), y el `fin` de la primera
        gana al `NULL` de su hermana. Asi un relampago que ya termino no frena
        los repasos de la tarde. Sin corrida `ok` del dia no se inventa nada:
        decide como hoy y `estado_vivo` (B1) frena la escritura.
        """
        if not externos:
            return set()
        corrida = conn.execute(
            "SELECT id FROM ingest_run"
            " WHERE source = 'promos_meli' AND ok"
            " AND (finished_at AT TIME ZONE 'UTC')::date = %s"
            " AND finished_at <= %s"
            " ORDER BY id DESC LIMIT 1",
            (hoy, ahora),
        ).fetchone()
        if corrida is None:
            return set()
        return {
            fila[0]
            for fila in conn.execute(
                "SELECT externo FROM promo_observacion"
                " WHERE ingest_run_id = %s AND platform = 'meli' AND externo = ANY(%s)"
                " GROUP BY promo_ref, clave_oferta, externo"
                " HAVING bool_or(estado IN ('activa', 'pendiente'))"
                " AND (max(fin) IS NULL OR max(fin) >= %s)",
                (corrida[0], list(externos), ahora),
            ).fetchall()
        }

    def _lectura_unidad(
        self,
        conn,
        unidad,
        meta,
        cuenta,
        *,
        hoy,
        ahora,
        config,
        obs_por_item,
        racha_por_lid,
        trafico_min,
        cubierto_hasta: object = _SIN_CACHE_LEDGER,
    ) -> Lectura:
        """La Lectura de una unidad con cuenta disponible (levanta ValueError)."""
        if cuenta is None:
            return lectura_error("precio_ausente", "sin escenario disponible")
        if isinstance(cuenta, str):
            return lectura_error(cuenta, f"escenario no disponible: {cuenta}")
        fees_escenario: Fees | str
        partido = partir_fees_meli(cuenta.fee_detalles, cuenta.componentes.fees.valor)
        if isinstance(partido, str):
            fees_escenario = partido
        else:
            variable, fijo = partido
            fees_escenario = Fees(
                total=cuenta.componentes.fees,
                variable=Importe(variable, cuenta.componentes.fees.moneda),
                fijo=Importe(fijo, cuenta.componentes.fees.moneda),
                impuesto_pendiente=False,
            )
        observacion = None
        fila_obs = obs_por_item.get(unidad.externo)
        if fila_obs is not None:
            precio_lista = None
            if fila_obs[5] == "con_original" and fila_obs[4] is not None:
                precio_lista = Importe(Decimal(fila_obs[4]), fila_obs[2])
            observacion = ObservacionPricing(
                precio=Importe(Decimal(fila_obs[1]), fila_obs[2]),
                observada_en=fila_obs[3],
                precio_lista=precio_lista,
            )
        historia = historia_meli_unidad(conn, unidad=unidad, hoy=hoy, cubierto_hasta=cubierto_hasta)
        return construir_lectura_unidad(
            conn,
            platform=self.clave,
            unidad=unidad,
            meta=meta,
            cuenta=cuenta,
            fees_escenario=fees_escenario,
            observacion=observacion,
            buy_box=None,
            historia=historia,
            hoy=hoy,
            config=config,
            racha_por_lid=racha_por_lid,
            trafico_min=trafico_min,
            ids={
                "escenario_id": cuenta.refs.escenario_id,
                "fee_observation_id": cuenta.refs.fee_observation_id,
                "oferta_observation_id": cuenta.refs.oferta_observation_id,
                "logistica_origen": cuenta.logistica_origen,
                "envio_muestra_id": cuenta.refs.envio_muestra_id,
                "product_id": cuenta.refs.product_id,
            },
        )

    def observado(
        self,
        conn,
        unidad: puerto.UnidadPrecio,
        *,
        despues_de: date,
        hasta: date,
    ) -> ObservacionPricing | None:
        """Ultima obs con precio en `(despues_de, hasta]` (espejo Amazon).

        `precio_lista` (PROMOCIONES 01 P2) sale de `precio_original` de la
        misma fila; `lectura_lista` es siempre True: MeLi lo trae en la
        misma lectura.
        """
        fila = conn.execute(
            "SELECT precio, moneda, observed_at, precio_original, precio_original_estado"
            " FROM meli_publicacion_observation"
            " WHERE item_id = %s AND precio IS NOT NULL"
            " AND metric_date > %s AND metric_date <= %s"
            " ORDER BY observed_at DESC, id DESC LIMIT 1",
            (unidad.externo, despues_de, hasta),
        ).fetchone()
        if fila is None:
            return None
        # PROMOCIONES 02 B3: con `precio_original_estado = 'ilegible'` el
        # `precio` pudo quedar rebajado por una promocion y no se puede
        # comparar: el cambio queda intacto hasta una lectura legible.
        if fila[4] == "ilegible":
            return None
        precio_lista = None
        if fila[4] == "con_original" and fila[3] is not None:
            precio_lista = Importe(Decimal(fila[3]), fila[1])
        return ObservacionPricing(
            precio=Importe(Decimal(fila[0]), fila[1]),
            observada_en=fila[2],
            precio_lista=precio_lista,
        )

    def cotizar(self, conn, oferta, precio: Importe) -> puerto.Cotizacion:
        """Cotiza los fees a este precio por `CotizadorMeli` (GET)."""
        self._exigir_clientes()
        if precio.moneda != oferta.price_currency:
            raise ValueError(
                f"moneda del pedido ({precio.moneda}) != moneda de la oferta"
                f" ({oferta.price_currency})"
            )

        def _reloj_base():
            fila = conn.execute("SELECT now() AT TIME ZONE 'UTC'").fetchone()[0]
            return fila.replace(tzinfo=UTC)

        resultado = self._fees.cotizar(oferta, precio.valor, ahora=_reloj_base)
        if resultado.estado != "success" or resultado.total_fees is None:
            return puerto.Cotizacion(
                precio=precio,
                fees=None,
                estimada_en=None,
                error_code=resultado.error_code or "desconocido",
            )
        try:
            detalles = tuple(_detalle_fee_meli(nodo) for nodo in (resultado.fee_details or []))
        except ValueError:
            # Arbol ilegible: error explicito del puerto, nunca una
            # cotizacion a medias ni una excepcion que tumbe la corrida.
            return puerto.Cotizacion(
                precio=precio,
                fees=None,
                estimada_en=None,
                error_code="fee_error:fee_detalle_ilegible",
            )
        # La fecha es la de la fuente (la que estampo el cotizador), no otra
        # llamada al reloj.
        return _cotizacion_de_arbol_meli(
            precio, resultado.total_fees, detalles, resultado.fees_estimated_at
        )

    def cotizacion_guardada(
        self, conn, *, evento: str, listing_id: int, hoy: date, oferta_id: int, pedido
    ) -> tuple[int, puerto.Cotizacion] | None:
        """La cotizacion de hoy para este intento, ya como `puerto.Cotizacion`.

        Solo reusa si es la misma oferta al mismo precio (si difiere,
        revienta visible: no se mezcla).
        """
        fila = conn.execute(
            "SELECT id, quoted_price, quoted_price_currency, total_fees, fee_details,"
            " estado, error_code, oferta_observation_id, fees_estimated_at"
            " FROM precio_cotizacion"
            " WHERE source_event_id = %s",
            (evento,),
        ).fetchone()
        if fila is None:
            return None
        (cid, precio_q, moneda_q, total, detalles, estado, codigo, oferta_guardada, estimada) = fila
        if (
            oferta_guardada != oferta_id
            or precio_q != pedido.precio.valor
            or moneda_q != pedido.precio.moneda
        ):
            raise ValueError(
                f"cotizacion {cid} de hoy no coincide con el pedido"
                f" (oferta {oferta_guardada}/{oferta_id}, {precio_q} {moneda_q}"
                f" vs {pedido.precio.valor} {pedido.precio.moneda})"
            )
        precio = Importe(Decimal(precio_q), moneda_q)
        if estado != "success":
            return cid, puerto.Cotizacion(
                precio=precio, fees=None, estimada_en=None, error_code=codigo or "desconocido"
            )
        detalles_q = tuple(_detalle_fee_meli(nodo) for nodo in (detalles or []))
        # La fecha viaja ORIGINAL (la de la fila), sin rejuvenecerla con now().
        return cid, _cotizacion_de_arbol_meli(precio, Decimal(total), detalles_q, estimada)

    def _en_promocion_por_ofertas(self, item_id: str) -> bool:
        """B1: lee `/seller-promotions/items/{id}` y dice si alguna oferta frena.

        Un DEAL `started` no aparece en `GET /items` como `original_price`
        (S5), asi que esta lectura es la que lo ve. `status` se traduce con el
        vocabulario cerrado `estado_desde_meli`: una oferta `activa` o
        `pendiente` frena; un `status` nulo o desconocido tambien (falla en
        cerrado). 404 = publicacion no elegible, sin ofertas (diseno 6.4): no
        es error. Cualquier otro fallo de esa lectura (429/5xx agotados,
        401/403, 400, respuesta que no es lista) es `PrecioVivoAusente`.
        """
        assert self._lector is not None
        path = f"/seller-promotions/items/{item_id}"
        try:
            filas, _fetched = self._lector.get_lista(path, {"app_version": "v2"})
        except ReputacionError as exc:
            if getattr(self._lector, "ultimo_estado", None) == 404:
                return False
            raise puerto.PrecioVivoAusente(f"promociones MeLi ilegibles: {exc}") from exc
        for fila in filas:
            estado = estado_desde_meli(fila.get("status"))
            if estado in ("activa", "pendiente") or estado is None:
                return True
        return False

    def estado_vivo(self, unidad: puerto.UnidadPrecio) -> puerto.EstadoVivo:
        """Precio propio, precio de lista y promocion, en el GET del item.

        PROMOCIONES 01 P2: `original_price` presente y legible es promocion
        (`con_original`); presente e ilegible tambien (fail-closed). Ausente o
        `None` no basta (PROMOCIONES 02 B1): un DEAL `started` no lo trae, asi
        que se lee la lista de ofertas de la publicacion. La moneda es la del
        item. Solo exige `self._lector`: la vitrina de solo lectura puede
        llamarlo.
        """
        self._exigir_lector()
        assert self._lector is not None
        try:
            datos, _fetched = self._lector.get(f"/items/{unidad.externo}")
        except ReputacionError as exc:
            raise puerto.PrecioVivoAusente(f"vivo MeLi ilegible: {exc}") from exc
        if not isinstance(datos, dict):
            raise puerto.PrecioVivoAusente("vivo MeLi ilegible: respuesta sin objeto")
        try:
            precio = Decimal(str(datos.get("price")))
            moneda = datos.get("currency_id")
        except (ArithmeticError, TypeError, ValueError) as exc:
            raise puerto.PrecioVivoAusente(f"vivo MeLi ilegible: {exc}") from exc
        if not precio.is_finite() or precio <= 0 or not moneda:
            raise puerto.PrecioVivoAusente("vivo MeLi ilegible: price/currency_id")
        precio_lista = None
        original = datos.get("original_price")
        en_promocion = original is not None
        if original is not None:
            try:
                lista = Decimal(str(original))
            except (ArithmeticError, TypeError, ValueError):
                lista = None
            if lista is not None and lista.is_finite() and lista > 0:
                precio_lista = Importe(lista, moneda)
        else:
            en_promocion = self._en_promocion_por_ofertas(unidad.externo)
        return puerto.EstadoVivo(
            precio=Importe(precio, moneda),
            precio_lista=precio_lista,
            en_promocion=en_promocion,
        )

    def _variaciones_vivas(self, item_id: str) -> set[str]:
        """Ids de variacion del item vivo (GET directo, sin cache)."""
        assert self._lector is not None
        try:
            datos, _fetched = self._lector.get(f"/items/{item_id}")
        except ReputacionError as exc:
            raise ValueError(f"vivo MeLi ilegible, sin PUT: {exc}") from exc
        variaciones = datos.get("variations") or []
        if not isinstance(variaciones, list):
            raise ValueError(f"vivo MeLi ilegible ({item_id}): variations no es lista")
        vivas: set[str] = set()
        for variacion in variaciones:
            if not isinstance(variacion, dict):
                raise ValueError(f"vivo MeLi ilegible ({item_id}): variacion rota")
            vid = variacion.get("id")
            if isinstance(vid, bool) or not isinstance(vid, (str, int)):
                raise ValueError(f"vivo MeLi ilegible ({item_id}): variacion sin id")
            vivas.add(str(vid))
        return vivas

    def escribir(self, unidad: puerto.UnidadPrecio, precio: Importe) -> puerto.Acuse:
        """PUT del precio via `MeliWriteClient`; devuelve el acuse saneado."""
        self._exigir_clientes()
        self.validar_destino(unidad)
        # Al entrar: cualquier fallo posterior (vivo u huerfanas) sella
        # su fila con la ruta real del item, no con "escribir".
        self._ruta_error = f"/items/{unidad.externo}"
        assert self._escritor is not None
        # MeLi borra cualquier variacion omitida en el PUT: se verifica contra
        # el estado vivo para frenar variaciones agregadas tras la ultima ingesta.
        vivas = self._variaciones_vivas(unidad.externo)
        variantes = [m.variante for m in unidad.miembros if m.variante]
        huerfanas = sorted(vivas - set(variantes))
        if huerfanas:
            raise ValueError(
                f"variaciones vivas sin mapear ({unidad.externo}): {','.join(huerfanas)}; sin PUT"
            )
        return self._escritor.poner_precio(unidad.externo, variantes, precio.valor, precio.moneda)

    def cerrar(self) -> None:
        """Cierra los clientes sin tumbar la corrida si uno falla."""
        for cliente in (self._lector, self._escritor, self._fees):
            cierre = getattr(cliente, "close", None)
            if callable(cierre):
                try:
                    cierre()
                except Exception as exc:
                    logger.warning(
                        "cerrar: fallo best-effort (%s): %s",
                        type(cliente).__name__,
                        type(exc).__name__,
                    )


Mercado = MercadoMeli
