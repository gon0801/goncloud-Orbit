"""Reader batch de escenarios de estimacion (S5).

Separa lectura + overlay de frescura + JOIN de procedencia del camino de
persistencia en `estimacion_repository`. Desde REPRICING 02 (0.b) tambien
es el UNICO lugar que conoce la forma del JSON `componentes` del escenario:
`leer_cuenta` desarma ese JSON y devuelve la cuenta tipada (o su motivo).

Tambien es el unico dueno de la vigencia de 48 h (`leer_margenes_vigentes`) que
comparten Promociones, MeLi Ads, /precios y la siembra de goals.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, NamedTuple

import psycopg
from psycopg.rows import namedtuple_row
from psycopg.types.json import Jsonb

from app.estimacion_insumos import FRESHNESS_LIMIT
from app.estimacion_universo import Universo, universo_de
from app.estimacion_venta import DetalleFee, detalles_fee_desde_json
from app.precio.puerto import RefsAuditoria
from app.precio.tipos import Componentes, Importe, MuestraEnvio, Tasas, divisor_de_iva
from app.promos.evaluacion import EDAD_MAXIMA, CuentaBase, SinCuenta, es_vieja

__all__ = [
    "ProcedenciaRefs",
    "EscenarioLeido",
    "CuentaLeida",
    "leer_escenarios",
    "leer_cuenta",
    "MargenVigente",
    "MOTIVOS_SIN_NOTICIA",
    "leer_margenes_vigentes",
    "leer_cuentas_para_promos",
    "leer_margenes_meli_para_ads",
    "ultimo_contexto",
]


@dataclass(frozen=True)
class ProcedenciaRefs:
    """Timestamps/vigencias reales de oferta, fee, costo y politica.

    Se JOINean en el reader; la proyeccion S5 no inventa a partir del
    observed_at del escenario ni de pertenencia.
    """

    oferta_fetched_at: datetime | None = None
    oferta_observed_at: datetime | None = None
    fee_fees_estimated_at: datetime | None = None
    fee_observed_at: datetime | None = None
    costo_valid_from: date | None = None
    costo_valid_to: date | None = None
    politica_valid_from: date | None = None
    politica_valid_to: date | None = None
    politica_label: str | None = None
    politica_settings: dict[str, Any] | None = None


# Fuentes S5 verificables (tablas/refs persistidas, no inventadas).
FUENTE_OFERTA = "oferta"
FUENTE_PRODUCT_FEES = "product_fees"
FUENTE_SKU_COST = "sku_cost"
FUENTE_POLITICA = "politica"


@dataclass(frozen=True)
class EscenarioLeido:
    id: int
    listing_id: int
    canal: str
    valoracion_date: date
    observed_at: datetime
    estado: str
    motivos: tuple[str, ...]
    contribucion: Decimal | None
    contribucion_pct: Decimal | None
    moneda: str | None
    componentes: list[dict[str, Any]]
    exclusiones: tuple[str, ...]
    canonical_input: dict[str, Any]
    context_fingerprint: str
    politica_version_id: int | None
    formula_version: str
    procedencia: ProcedenciaRefs | None = None


def leer_escenarios(
    conn: psycopg.Connection,
    listing_ids: list[int],
    *,
    as_of: datetime,
) -> list[EscenarioLeido]:
    """Reader batch: latest observed_at <= as_of por listing, sin N+1."""
    if not listing_ids:
        return []
    if as_of.tzinfo is None:
        raise ValueError("as_of debe incluir zona horaria")
    as_of_utc = as_of.astimezone(UTC)
    dia_as_of = as_of_utc.date()
    filas = conn.execute(
        "SELECT DISTINCT ON (e.listing_id)"
        " e.id, e.listing_id, e.canal, e.valoracion_date, e.observed_at, e.estado, e.motivos,"
        " e.contribucion, e.contribucion_pct, e.moneda, e.componentes, e.exclusiones,"
        " e.canonical_input, e.context_fingerprint, e.politica_version_id, e.formula_version,"
        " o.fetched_at, o.observed_at,"
        " f.fees_estimated_at, f.observed_at,"
        " c.valid_from, c.valid_to,"
        " p.valid_from, p.valid_to, p.label, p.settings"
        " FROM estimacion_escenario e"
        " LEFT JOIN estimacion_oferta_observation o ON o.id = e.oferta_observation_id"
        " LEFT JOIN estimacion_fee_observation f ON f.id = e.fee_observation_id"
        " LEFT JOIN sku_cost c ON c.id = e.sku_cost_id"
        " LEFT JOIN estimacion_politica_version p ON p.id = e.politica_version_id"
        " WHERE e.listing_id = ANY(%s) AND e.observed_at <= %s"
        " ORDER BY e.listing_id, e.observed_at DESC, e.id DESC",
        (listing_ids, as_of_utc),
    ).fetchall()
    resultado: list[EscenarioLeido] = []
    for f in filas:
        motivos_raw = f[6] or []
        exclusiones_raw = f[11] or []
        motivos = tuple(motivos_raw)
        estado = f[5]
        contribucion = f[7]
        contribucion_pct = f[8]
        moneda = f[9]
        componentes = list(f[10] or [])
        oferta_fetched_at = f[16]
        motivos_invalidacion: list[str] = []
        if f[3] != dia_as_of:
            motivos_invalidacion.append("valoracion_desactualizada")
        if oferta_fetched_at is not None:
            if oferta_fetched_at > as_of_utc:
                motivos_invalidacion.append("oferta_futura")
            elif as_of_utc - oferta_fetched_at > FRESHNESS_LIMIT:
                motivos_invalidacion.append("oferta_desactualizada")
        if motivos_invalidacion and estado == "disponible":
            estado = "desactualizada"
            motivos = tuple(dict.fromkeys((*motivos, *motivos_invalidacion)))
            contribucion = None
            contribucion_pct = None
            moneda = None
        procedencia = ProcedenciaRefs(
            oferta_fetched_at=f[16],
            oferta_observed_at=f[17],
            fee_fees_estimated_at=f[18],
            fee_observed_at=f[19],
            costo_valid_from=f[20],
            costo_valid_to=f[21],
            politica_valid_from=f[22],
            politica_valid_to=f[23],
            politica_label=f[24],
            politica_settings=dict(f[25]) if f[25] is not None else None,
        )
        resultado.append(
            EscenarioLeido(
                id=f[0],
                listing_id=f[1],
                canal=f[2],
                valoracion_date=f[3],
                observed_at=f[4],
                estado=estado,
                motivos=motivos,
                contribucion=contribucion,
                contribucion_pct=contribucion_pct,
                moneda=moneda,
                componentes=componentes,
                exclusiones=tuple(exclusiones_raw),
                canonical_input=dict(f[12] or {}),
                context_fingerprint=f[13],
                politica_version_id=f[14],
                formula_version=f[15],
                procedencia=procedencia,
            )
        )
    return resultado


@dataclass(frozen=True)
class CuentaLeida:
    """El escenario vigente de un listing desarmado y validado.

    No es `Cuenta` completa: esta cuenta conserva el arbol de fees SIN
    partir (un escenario sin ReferralFee unico debe seguir siendo evaluable
    en tolerancia); quien necesita `(ref, fijo)` lo parte con
    `objetivo.derivar_ref_fijo`.
    """

    componentes: Componentes
    fee_detalles: tuple[DetalleFee, ...]
    precio_cotizado: Importe
    iva_divisor: Decimal
    isr_tasa: Decimal
    precio_incluye_iva: bool
    oferta_observada_en: datetime
    tasas: Tasas
    refs: RefsAuditoria
    canal: str
    # REPRICING 02 F.3: columnas del escenario (crudas). None en filas
    # viejas: cada llamador cae a derivar del arbol con `derivar_ref_fijo`.
    logistica_origen: str | None = None
    envio_muestra: MuestraEnvio | None = None
    fee_variable: Decimal | None = None
    fee_fijo: Decimal | None = None
    fee_cotizable: bool | None = None
    referral_fee_iva_multiplicador: Decimal = Decimal("1")


def _importe(valor, moneda: str, *, campo: str) -> Importe:
    if valor is None or moneda is None:
        raise ValueError(f"{campo} sin valor o sin moneda")
    return Importe(Decimal(valor), moneda)


def _componentes_por_nombre(componentes: list) -> dict:
    try:
        return {c["nombre"]: c for c in componentes}
    except (KeyError, TypeError) as exc:
        raise ValueError(f"componentes no son lista de dicts: {componentes!r}") from exc


_SQL_CUENTA_DETALLE = (
    "SELECT e.oferta_observation_id, e.fee_observation_id, e.envio_muestra_id,"
    " e.logistica_origen, e.miembro_product_id, e.fee_variable, e.fee_fijo, e.fee_cotizable,"
    " o.id, o.price_amount, o.price_currency, o.observed_at,"
    " f.id, f.total_fees, f.quoted_price_currency, f.fee_details,"
    " m.id, m.product_id, m.platform, m.canal, m.origen, m.valor, m.valor_currency,"
    " m.envios, m.donantes, m.ventana_desde, m.ventana_hasta, m.regla_version,"
    " e.platform::text"
    " FROM estimacion_escenario e"
    " LEFT JOIN estimacion_oferta_observation o ON o.id = e.oferta_observation_id"
    " LEFT JOIN estimacion_fee_observation f ON f.id = e.fee_observation_id"
    " LEFT JOIN precio_envio_muestra m ON m.id = e.envio_muestra_id"
    " WHERE e.id = %s"
)


def leer_cuenta(
    conn: psycopg.Connection, listing_id: int, *, as_of: datetime
) -> CuentaLeida | str | None:
    """Escenario vigente ya tipado, su primer motivo o `None` sin escenario.

    `str` = el escenario existe pero no esta `disponible` (B4: sin mas
    lecturas, el motivo real de S2 viaja tal cual). `ValueError` = el
    escenario esta `disponible` pero sus piezas no cuadran (el llamador lo
    vuelve `escenario_incoherente` con este texto de diagnostico).
    """
    escenarios = leer_escenarios(conn, [listing_id], as_of=as_of)
    if not escenarios:
        return None
    esc = escenarios[0]
    if esc.estado != "disponible":
        return esc.motivos[0] if esc.motivos else "estimacion_motivo_desconocido"

    fila = conn.execute(_SQL_CUENTA_DETALLE, (esc.id,)).fetchone()
    if fila is None:
        raise ValueError(f"escenario {esc.id} desaparecio")
    (
        oferta_id,
        fee_id,
        muestra_id,
        l_origen,
        miembro,
        fee_var,
        fee_fijo,
        fee_cot,
        oferta_existe,
        p_valor,
        p_moneda,
        oferta_obs_en,
        fee_existe,
        fee_total,
        fee_moneda,
        fee_detalles_raw,
        m_id,
        m_pid,
        m_plat,
        m_canal,
        m_origen,
        m_valor,
        m_moneda,
        m_envios,
        m_donantes,
        m_desde,
        m_hasta,
        m_regla,
        plat_esc,
    ) = fila
    universo = universo_de(plat_esc, esc.canal)
    motivo_cobro = _motivo_envio_cobrado(universo, esc.componentes)
    if motivo_cobro is not None:
        return motivo_cobro
    muestra = None
    if muestra_id is not None:
        if m_id is None:
            raise ValueError(f"muestra {muestra_id} del escenario {esc.id} ausente")
        muestra = MuestraEnvio(
            id=m_id,
            product_id=m_pid,
            plataforma=str(m_plat),
            canal=str(m_canal),
            origen=m_origen,
            valor=Importe(m_valor, str(m_moneda)),
            envios=m_envios,
            donantes=m_donantes,
            ventana=(m_desde, m_hasta),
            regla_version=m_regla,
        )
    if oferta_existe is None:
        raise ValueError(f"oferta {oferta_id} del escenario {esc.id} ausente")
    if fee_existe is None:
        raise ValueError(f"fee {fee_id} del escenario {esc.id} ausente")

    partes = _componentes_por_nombre(esc.componentes)
    es_s4 = esc.formula_version == "S4"
    try:
        bruto = partes["precio_bruto"]
        ingreso_c = partes["ingreso_normalizado"]
        costo_c = partes["costo_normalizado"]
        envio_c = partes["logistica"]
        isr_c = partes["isr"]
        fee_c = partes.get("fee_total")
        monedas = {
            p_moneda,
            ingreso_c.get("moneda_normalizada"),
            costo_c.get("moneda_normalizada"),
            fee_moneda,
            envio_c.get("moneda_normalizada"),
            isr_c.get("moneda_normalizada"),
        }
        if fee_c is not None and fee_c.get("moneda_normalizada") is not None:
            monedas.add(fee_c.get("moneda_normalizada"))
        envio_cobrado = Decimal(0)
        if universo is not None and universo.cobra_envio:
            envio_cobrado_c = partes["envio_cobrado"]
            envio_cobrado = Decimal(str(envio_cobrado_c.get("importe_normalizado")))
            monedas.add(envio_cobrado_c.get("moneda_normalizada"))
        if es_s4:
            ret_iva_c = partes["retencion_iva"]
            monedas.add(ret_iva_c.get("moneda_normalizada"))
            if esc.procedencia is None or esc.procedencia.politica_settings is None:
                raise ValueError(f"escenario S4 {esc.id} sin settings de politica")
            mult_raw = esc.procedencia.politica_settings.get("referral_fee_iva_multiplicador")
            if mult_raw is None:
                raise ValueError(f"escenario S4 {esc.id} sin referral_fee_iva_multiplicador")
            mult_ref = Decimal(str(mult_raw))
            if not mult_ref.is_finite() or mult_ref < Decimal("1"):
                raise ValueError(
                    f"escenario S4 {esc.id} con referral_fee_iva_multiplicador invalido: {mult_ref}"
                )
            fee_efectivo = (
                fee_c.get("importe_normalizado")
                if fee_c is not None and fee_c.get("importe_normalizado") is not None
                else fee_total
            )
            retenciones_total = Decimal(str(isr_c.get("importe_normalizado"))) + Decimal(
                str(ret_iva_c.get("importe_normalizado"))
            )
        else:
            mult_ref = Decimal("1")
            fee_efectivo = fee_total
            retenciones_total = isr_c.get("importe_normalizado")
        if len(monedas) != 1:
            raise ValueError(
                f"escenario {esc.id} con monedas divergentes: {sorted(map(str, monedas))}"
            )
        comp = Componentes(
            p_actual=_importe(p_valor, p_moneda, campo="p_actual"),
            ingreso=_importe(ingreso_c.get("importe_normalizado"), p_moneda, campo="ingreso"),
            costo=_importe(costo_c.get("importe_normalizado"), p_moneda, campo="costo"),
            fees=_importe(fee_efectivo, p_moneda, campo="fees"),
            envio=_importe(envio_c.get("importe_normalizado"), p_moneda, campo="envio"),
            isr=_importe(retenciones_total, p_moneda, campo="isr"),
            envio_cobrado=_importe(envio_cobrado, p_moneda, campo="envio_cobrado"),
        )
        if comp.ingreso.valor <= 0:
            raise ValueError(f"escenario {esc.id} con ingreso no positivo")
        divisor_iva = divisor_de_iva(
            Decimal(bruto.get("importe_normalizado")),
            comp.ingreso.valor,
            comp.envio_cobrado.valor,
        )
        isr_tasa = comp.isr.valor / comp.ingreso.valor
        try:
            detalles = detalles_fee_desde_json(fee_detalles_raw, estricto=False)
        except ValueError as exc:
            raise ValueError(f"fee_details del escenario {esc.id}: {exc}") from exc
    except KeyError as exc:
        raise ValueError(f"escenario {esc.id} sin componente {exc}") from exc
    except (InvalidOperation, TypeError, AttributeError) as exc:
        raise ValueError(f"escenario {esc.id} con componentes podridos: {exc}") from exc

    return CuentaLeida(
        componentes=comp,
        fee_detalles=detalles,
        precio_cotizado=_importe(p_valor, p_moneda, campo="precio_cotizado"),
        iva_divisor=divisor_iva,
        isr_tasa=isr_tasa,
        precio_incluye_iva=divisor_iva != 1,
        oferta_observada_en=oferta_obs_en,
        tasas=Tasas(
            iva_divisor=divisor_iva,
            precio_incluye_iva=divisor_iva != 1,
            retencion_tasa=isr_tasa,
        ),
        refs=RefsAuditoria(
            escenario_id=esc.id,
            fee_observation_id=fee_id,
            oferta_observation_id=oferta_id,
            envio_muestra_id=muestra_id,
            product_id=miembro,
        ),
        canal=esc.canal,
        logistica_origen=l_origen,
        envio_muestra=muestra,
        fee_variable=fee_var,
        fee_fijo=fee_fijo,
        fee_cotizable=fee_cot,
        referral_fee_iva_multiplicador=mult_ref,
    )


# Vigencia del margen (MELI FIXES 02 1.1): el unico lugar que decide si la
# cuenta de una publicacion sigue valiendo. Una fila "sin noticia" es la que
# solo dice que no se pudo refrescar un insumo (de noche, en feriado o con la
# cotizacion caida): no tapa la cuenta anterior, que vive `EDAD_MAXIMA`.
MOTIVOS_SIN_NOTICIA = (
    "oferta_desactualizada",
    "costo_desactualizado",
    "fx_desactualizado",
    "fx_ausente",
    "fee_no_disponible",
)

Situacion = Literal["vigente", "vencido", "invalidado"]
# Lo que dejo de ser igual entre la cuenta guardada y la publicacion de hoy.
Cambio = Literal["precio", "costo", "sku", "producto"]


@dataclass(frozen=True)
class MargenVigente:
    """La fila efectiva de una publicacion y si su margen sigue valiendo."""

    listing_id: int
    escenario_id: int
    situacion: Situacion
    observada_en: datetime
    estado: str
    motivos: tuple[str, ...]
    formula_version: str
    contribucion: Decimal | None
    contribucion_pct: Decimal | None
    moneda: str | None
    canal: str
    logistica_origen: str | None
    componentes: list
    fee_variable: Decimal | None
    fee_fijo: Decimal | None
    fee_observation_id: int | None
    oferta_observation_id: int | None
    cambio: Cambio | None = None


_SQL_MARGEN_EFECTIVO = """
SELECT DISTINCT ON (e.listing_id)
       e.listing_id, e.id AS escenario_id, e.estado, e.motivos, e.observed_at,
       e.formula_version, e.contribucion, e.contribucion_pct, e.moneda,
       e.canal::text AS canal, e.platform::text AS platform, e.logistica_origen,
       e.componentes, e.fee_variable, e.fee_fijo, e.fee_observation_id,
       e.oferta_observation_id,
       e.seller_sku, e.sku_cost_id, e.miembro_product_id,
       e.canonical_input -> 'miembros' AS miembros,
       (e.estado <> 'disponible' AND jsonb_array_length(e.motivos) > 0
        AND e.motivos <@ %(sin_noticia)s) AS sin_noticia
  FROM estimacion_escenario e
 WHERE e.listing_id = ANY(%(ids)s) AND e.observed_at <= %(as_of)s{ventana}
 ORDER BY e.listing_id, sin_noticia, e.observed_at DESC, e.id DESC
"""
# La ventana entra por el indice `estimacion_escenario_as_of`; sin ella la
# consulta recorre todo el historial (append-only) de cada publicacion.
_VENTANA = " AND e.valoracion_date >= %(desde_dia)s AND e.observed_at >= %(desde)s"


class _Variante(NamedTuple):
    """Lo que entro en la cuenta por cada variante (Amazon: una sola)."""

    sku: str
    product_id: int | None
    sku_cost_id: int | None


class _Costo(NamedTuple):
    importe: Decimal
    moneda: str
    con_iva: bool


def _variantes_de(fila: Any) -> list[_Variante]:
    if fila.miembros:
        return [
            _Variante(m["sku"], m.get("product_id"), m.get("sku_cost_id")) for m in fila.miembros
        ]
    return [_Variante(fila.seller_sku, fila.miembro_product_id, fila.sku_cost_id)]


def _cambios_de_identidad(
    conn: psycopg.Connection, filas: list[Any], as_of: datetime
) -> dict[int, Cambio]:
    """Que cambio desde que se calculo cada cuenta; sin entrada, nada cambio.

    Compara valores, no ids: una recarga identica de costos o una oferta nueva
    con el mismo precio no invalidan. No mira la corrida que valido el costo,
    que de noche esta atrasada sin que el costo haya cambiado.
    """
    if not filas:
        return {}
    ids = [f.listing_id for f in filas]
    listings = dict(conn.execute("SELECT id, seller_sku FROM listing WHERE id = ANY(%s)", (ids,)))
    activos: dict[int, list[tuple[str, int | None]]] = {}
    for lid, sku, pid in conn.execute(
        "SELECT listing_id, seller_sku, product_id FROM v_precio_unidad_miembro"
        " WHERE listing_id = ANY(%s)",
        (ids,),
    ):
        activos.setdefault(lid, []).append((sku, pid))
    ultima_oferta = {
        lid: (importe, moneda)
        for lid, importe, moneda in conn.execute(
            "SELECT DISTINCT ON (listing_id) listing_id, price_amount, price_currency"
            " FROM estimacion_oferta_observation"
            " WHERE listing_id = ANY(%s) AND observed_at <= %s"
            " ORDER BY listing_id, observed_at DESC, id DESC",
            (ids, as_of),
        )
    }
    oferta_usada = {
        oid: (importe, moneda)
        for oid, importe, moneda in conn.execute(
            "SELECT id, price_amount, price_currency FROM estimacion_oferta_observation"
            " WHERE id = ANY(%s)",
            ([f.oferta_observation_id for f in filas if f.oferta_observation_id],),
        )
    }
    variantes = {f.listing_id: _variantes_de(f) for f in filas}
    costo_usado = {
        cid: (pid, _Costo(importe, moneda, iva))
        for cid, pid, importe, moneda, iva in conn.execute(
            "SELECT id, product_id, cost_amount, cost_currency, includes_tax"
            " FROM sku_cost WHERE id = ANY(%s)",
            ([v.sku_cost_id for vs in variantes.values() for v in vs if v.sku_cost_id],),
        )
    }
    productos = {
        v.product_id or costo_usado[v.sku_cost_id][0]
        for vs in variantes.values()
        for v in vs
        if v.sku_cost_id in costo_usado
    }
    dia = as_of.date()
    costos_de_hoy: dict[int, list[_Costo]] = {}
    for pid, importe, moneda, iva in conn.execute(
        "SELECT product_id, cost_amount, cost_currency, includes_tax FROM sku_cost"
        " WHERE product_id = ANY(%s) AND valid_from <= %s"
        " AND (valid_to IS NULL OR valid_to > %s) AND cost_amount > 0",
        (list(productos), dia, dia),
    ):
        costos_de_hoy.setdefault(pid, []).append(_Costo(importe, moneda, iva))

    cambios: dict[int, Cambio] = {}
    for f in filas:
        lid = f.listing_id
        usada = oferta_usada.get(f.oferta_observation_id)
        if usada is not None and ultima_oferta.get(lid, usada) != usada:
            cambios[lid] = "precio"
        elif any(
            costos_de_hoy.get(v.product_id or costo_usado[v.sku_cost_id][0])
            != [costo_usado[v.sku_cost_id][1]]
            for v in variantes[lid]
            if v.sku_cost_id in costo_usado
        ):
            cambios[lid] = "costo"
        elif f.seller_sku != listings[lid]:
            cambios[lid] = "sku"
        elif Counter((v.sku, v.product_id) for v in variantes[lid]) != Counter(
            activos.get(lid, [])
        ):
            cambios[lid] = "producto"
    return cambios


def leer_margenes_vigentes(
    conn: psycopg.Connection,
    listing_ids: list[int],
    *,
    as_of: datetime,
    max_edad: timedelta = EDAD_MAXIMA,
) -> dict[int, MargenVigente]:
    """El margen de cada publicacion a `as_of`; sin escenario = sin entrada.

    La fila efectiva es la ultima que no sea "sin noticia" (si no hay ninguna,
    la ultima a secas). `invalidado` si la efectiva no es `disponible`;
    `vencido` si lo es y pasa de `max_edad`; si no, `vigente`, salvo que
    precio, costo, SKU o producto ya no sean los de la cuenta: `invalidado`
    con `cambio`.
    """
    if not listing_ids:
        return {}
    if as_of.tzinfo is None:
        raise ValueError("as_of debe incluir zona horaria")
    as_of_utc = as_of.astimezone(UTC)
    desde = as_of_utc - max_edad
    params = {
        "ids": list(listing_ids),
        "as_of": as_of_utc,
        "sin_noticia": Jsonb(list(MOTIVOS_SIN_NOTICIA)),
        "desde": desde,
        "desde_dia": desde.date() - timedelta(days=1),
    }
    with conn.cursor(row_factory=namedtuple_row) as cursor:
        recientes = cursor.execute(_SQL_MARGEN_EFECTIVO.format(ventana=_VENTANA), params).fetchall()
        filas = {f.listing_id: f for f in recientes if not f.sin_noticia}
        resto = [lid for lid in params["ids"] if lid not in filas]
        if resto:
            historial = cursor.execute(
                _SQL_MARGEN_EFECTIVO.format(ventana=""), {**params, "ids": resto}
            ).fetchall()
            filas.update({f.listing_id: f for f in historial})

    situaciones: dict[int, Situacion] = {}
    motivos_cobro: dict[int, str] = {}
    for listing_id, f in filas.items():
        if f.estado != "disponible":
            situaciones[listing_id] = "invalidado"
            continue
        motivo = _motivo_envio_cobrado(universo_de(f.platform, f.canal), list(f.componentes or []))
        if motivo is not None:
            motivos_cobro[listing_id] = motivo
            situaciones[listing_id] = "invalidado"
        elif es_vieja(f.observed_at, as_of_utc, max_edad):
            situaciones[listing_id] = "vencido"
        else:
            situaciones[listing_id] = "vigente"
    cambios = _cambios_de_identidad(
        conn,
        [f for lid, f in filas.items() if situaciones[lid] == "vigente"],
        as_of_utc,
    )

    margenes: dict[int, MargenVigente] = {}
    for listing_id, f in filas.items():
        cambio = cambios.get(listing_id)
        motivo_cobro = motivos_cobro.get(listing_id)
        margenes[listing_id] = MargenVigente(
            listing_id=listing_id,
            escenario_id=f.escenario_id,
            situacion="invalidado" if cambio is not None else situaciones[listing_id],
            observada_en=f.observed_at,
            estado="incompleta" if motivo_cobro is not None else f.estado,
            motivos=(motivo_cobro,) if motivo_cobro is not None else tuple(f.motivos or ()),
            formula_version=f.formula_version,
            contribucion=None if motivo_cobro is not None else f.contribucion,
            contribucion_pct=None if motivo_cobro is not None else f.contribucion_pct,
            moneda=None if motivo_cobro is not None else f.moneda,
            canal=f.canal,
            logistica_origen=f.logistica_origen,
            componentes=list(f.componentes or []),
            fee_variable=f.fee_variable,
            fee_fijo=f.fee_fijo,
            fee_observation_id=f.fee_observation_id,
            oferta_observation_id=f.oferta_observation_id,
            cambio=cambio,
        )
    return margenes


def leer_margenes_meli_para_ads(
    conn: psycopg.Connection,
    *,
    as_of: datetime,
    max_edad: timedelta = EDAD_MAXIMA,
) -> tuple[dict[str, Decimal | None], dict[str, Decimal | None], bool]:
    """Margen (pct y contribucion MXN) por `item_id` de MeLi y si hay fuente.

    Cada publicacion tiene margen solo si esta `vigente` y es S4. El tercer
    valor es falso cuando ninguna lo esta: la estimacion esta caida.
    """
    items = dict(
        conn.execute("SELECT id, external_id FROM listing WHERE platform = 'meli'").fetchall()
    )
    margenes: dict[str, Decimal | None] = {}
    contribuciones: dict[str, Decimal | None] = {}
    hay_fuente = False
    leidos = leer_margenes_vigentes(conn, list(items), as_of=as_of, max_edad=max_edad)
    for listing_id, margen in leidos.items():
        sirve = margen.situacion == "vigente" and margen.formula_version == "S4"
        hay_fuente = hay_fuente or sirve
        pct = margen.contribucion_pct if sirve else None
        item_id = items[listing_id]
        margenes[item_id] = pct
        contribuciones[item_id] = margen.contribucion if pct is not None else None
    return margenes, contribuciones, hay_fuente


def _importe_componente(partes: dict, nombre: str) -> Decimal | None:
    """`importe_normalizado` de una pieza de `componentes` como Decimal."""
    parte = partes.get(nombre)
    if not isinstance(parte, dict):
        return None
    valor = parte.get("importe_normalizado")
    if valor is None:
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _motivo_envio_cobrado(universo: Universo | None, componentes: list) -> str | None:
    """Universo con `cobra_envio`: sin componente `envio_cobrado` no hay cuenta (cero vale)."""
    if universo is None or not universo.cobra_envio:
        return None
    try:
        partes = _componentes_por_nombre(componentes)
    except ValueError:
        return "envio_sin_historia"
    return "envio_sin_historia" if _importe_componente(partes, "envio_cobrado") is None else None


def leer_cuentas_para_promos(
    conn: psycopg.Connection,
    listing_ids: list[int],
    *,
    as_of: datetime,
    max_edad: timedelta = EDAD_MAXIMA,
) -> dict[int, CuentaBase | SinCuenta]:
    """La cuenta vigente por publicacion, en la forma de la seccion 6.2.

    No filtra por formula: en Amazon una transicion negativa escribe S3 y la
    cuenta tambien sirve. Devuelve la fila cruda (estado, `observed_at` y
    montos) y NUNCA un motivo: los motivos de `sin_datos` son de
    `app/promos/evaluacion.py`, y este modulo no toca el candado de
    `MOTIVOS_ESTIMACION` (`tests/test_precio02_contratos.py`).

    Sin cuenta, un estado distinto de `disponible`, una pieza faltante o una
    fila de mas de `max_edad` dan `SinCuenta`; `evaluar` lo convierte en el
    motivo visible.
    """
    cuentas: dict[int, CuentaBase | SinCuenta] = {}
    margenes = leer_margenes_vigentes(conn, listing_ids, as_of=as_of, max_edad=max_edad)
    for listing_id, margen in margenes.items():
        estado, observada = margen.estado, margen.observada_en
        if margen.situacion != "vigente":
            cuentas[listing_id] = SinCuenta(
                estado=estado, observada_en=observada, vencida=margen.situacion == "vencido"
            )
            continue
        moneda, fee_variable, fee_fijo = margen.moneda, margen.fee_variable, margen.fee_fijo
        try:
            partes = _componentes_por_nombre(margen.componentes)
        except ValueError:
            cuentas[listing_id] = SinCuenta(estado=estado, observada_en=observada)
            continue
        precio = _importe_componente(partes, "precio_bruto")
        costo = _importe_componente(partes, "costo_normalizado")
        envio = _importe_componente(partes, "logistica")
        isr = _importe_componente(partes, "isr")
        retencion_iva = _importe_componente(partes, "retencion_iva")
        if retencion_iva is None:
            retencion_iva = _importe_componente(partes, "retencion_iva_conciliacion")
        if (
            precio is None
            or precio <= 0
            or costo is None
            or envio is None
            or isr is None
            or retencion_iva is None
            or fee_variable is None
            or fee_fijo is None
        ):
            cuentas[listing_id] = SinCuenta(estado=estado, observada_en=observada)
            continue
        envio_cobrado = _importe_componente(partes, "envio_cobrado") or Decimal(0)
        ingreso = _importe_componente(partes, "ingreso_normalizado")
        retencion = isr + retencion_iva
        if envio_cobrado != 0 and (ingreso is None or ingreso <= 0):
            cuentas[listing_id] = SinCuenta(estado=estado, observada_en=observada)
            continue
        tasa = retencion / ingreso if ingreso else Decimal(0)
        envio_neto = envio_cobrado * (Decimal(1) - tasa)
        proporcional = (Decimal(fee_variable) + retencion - envio_cobrado * tasa) / precio
        cuentas[listing_id] = CuentaBase(
            moneda=str(moneda),  # type: ignore[arg-type]
            precio=precio,
            costo=costo,
            envio=envio,
            fee_fijo=Decimal(fee_fijo),
            proporcional=proporcional,
            envio_cobrado=envio_neto,
            observada_en=observada,
        )
    return cuentas


def ultimo_contexto(
    conn: psycopg.Connection,
    listing_id: int,
    *,
    as_of: datetime,
) -> dict[str, Any] | None:
    """Ultimo escenario disponible del listing hasta as_of; None sin contexto.

    `seller_sku` y `asin` son los de la publicacion hoy: el disparador solo
    acepta esos, y con un SKU cambiado la fila anterior lleva el viejo.
    """
    fila = conn.execute(
        "SELECT e.canal, e.context_fingerprint, e.platform, l.seller_sku, l.external_id,"
        " e.source_event_id"
        " FROM estimacion_escenario e JOIN listing l ON l.id = e.listing_id"
        " WHERE e.listing_id = %s"
        " AND e.estado = 'disponible'"
        " AND e.observed_at <= %s"
        " ORDER BY e.observed_at DESC LIMIT 1",
        (listing_id, as_of),
    ).fetchone()
    if fila is None:
        return None
    return {
        "canal": fila[0],
        "context_fingerprint": fila[1],
        "platform": fila[2],
        "seller_sku": fila[3],
        "asin": fila[4],
        "escenario_base_source_event_id": fila[5],
    }
