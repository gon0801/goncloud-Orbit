"""Modelo de vista de /promociones (PROMOCIONES 01 P5; solo lectura).

Arma lo que pinta la pantalla desde tres fuentes:

- `v_promo_vigente`: las ofertas de la ultima corrida `ok` por plataforma;
- `ingest_run`: la edad de la foto que alimenta el pie «Leido hace X horas»;
- `leer_cuentas_para_promos`: la cuenta S4 vigente de cada publicacion.

El evaluador (`app/promos/evaluacion.py`) es el unico que decide; aqui solo se
juntan datos y se preparan textos y numeros en cadenas (nunca `float`, Regla 4).
No escribe nada: el simulador recalcula en memoria y no guarda.
"""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

import psycopg

from app.estimacion_reader import leer_cuentas_para_promos
from app.promos.evaluacion import (
    EDAD_MAXIMA,
    UMBRAL_POR_DEFECTO,
    CuentaBase,
    Evaluacion,
    SinCuenta,
    evaluar,
)
from app.promos.modelo import (
    Financiamiento,
    OfertaPromo,
    Plataforma,
    Rango,
    es_invitacion,
    fusionar,
    moneda_de,
    tipo_de,
)
from app.promos.referencia import precios_de_referencia

__all__ = [
    "EDAD_AVISO",
    "PLATAFORMAS",
    "carga_promociones",
    "simula",
]

PLATAFORMAS: tuple[Plataforma, ...] = ("meli", "amazon_mx", "amazon_us")
# Despues de 36 h la foto se avisa arriba (seccion 9 del diseno).
EDAD_AVISO = dt.timedelta(hours=36)
# Tope del selector del simulador: la pantalla no lista miles de productos.
LIMITE_SIMULADOR = 200
_COLUMNAS = (
    "platform, fuente, promo_ref, clave_oferta, tipo, nombre, inicio, fin,"
    " limite_aceptar, externo, listing_id, estado, moneda, precio_lista,"
    " precio_promo, precio_min, precio_max, precio_sugerido, descuento_pct,"
    " cargo_promocion, paga, plataforma_pct, vendedor_pct, stock_min, stock_max,"
    " ref_plataforma"
)
_SQL_VIGENTES = (
    f"SELECT {_COLUMNAS} FROM v_promo_vigente WHERE platform = %s"
    " ORDER BY promo_ref, externo, clave_oferta, fuente"
)
_SQL_ULTIMA_CORRIDA = (
    "SELECT started_at, finished_at FROM ingest_run"
    " WHERE source = %s AND ok"
    " ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1"
)
_SQL_NOMBRES = (
    "SELECT l.id, p.name, l.seller_sku, l.external_id"
    " FROM listing l JOIN product p ON p.id = l.product_id"
    " WHERE l.id = ANY(%s)"
)
# A9: solo los `aceptar` efectivos. Una `salir` `aceptada` ya marco el
# `aceptar` como `superada` (`_SQL_SUPERA_CONTRARIA`), asi que no aparece; una
# `salir` `enviada_sin_acuse` NO debe esconder el boton porque A4 permite
# reintentarla.
_SQL_ACEPTAR_EFECTIVO = (
    "SELECT promo_ref, clave_oferta, externo FROM promo_accion"
    " WHERE platform = %s AND accion = 'aceptar'"
    "   AND estado IN ('aceptada', 'enviada_sin_acuse')"
    " ORDER BY id"
)
_SQL_PRODUCTOS = (
    "SELECT DISTINCT ON (e.listing_id)"
    "       e.listing_id, p.name, l.seller_sku, l.external_id"
    "  FROM estimacion_escenario e"
    "  JOIN listing l ON l.id = e.listing_id"
    "  JOIN product p ON p.id = l.product_id"
    " WHERE l.platform = %s AND e.estado = 'disponible'"
    "   AND e.observed_at <= %s AND e.observed_at >= %s"
    " ORDER BY e.listing_id, e.observed_at DESC, e.id DESC"
    " LIMIT %s"
)
# El total sin el tope: la pantalla avisa «mostrando 200 de N» cuando N supera
# `LIMITE_SIMULADOR`, con la misma condicion que `_SQL_PRODUCTOS`.
_SQL_TOTAL_PRODUCTOS = (
    "SELECT count(DISTINCT e.listing_id)"
    "  FROM estimacion_escenario e"
    "  JOIN listing l ON l.id = e.listing_id"
    " WHERE l.platform = %s AND e.estado = 'disponible'"
    "   AND e.observed_at <= %s AND e.observed_at >= %s"
)
_SQL_PLATAFORMA_LISTING = "SELECT platform FROM listing WHERE id = %s"


def _decimal(valor: object) -> Decimal | None:
    if valor is None:
        return None
    try:
        return Decimal(str(valor))
    except (ArithmeticError, TypeError, ValueError):
        return None


def _texto_decimal(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)


def _texto_literal(valor: Decimal | None) -> str | None:
    """Decimal sin ceros de cola, para `min`/`max`/`value` de un input HTML."""
    return None if valor is None else format(valor.normalize(), "f")


def _iso(valor: object) -> str | None:
    return valor.isoformat() if isinstance(valor, dt.datetime) else None


def _oferta(fila: tuple) -> OfertaPromo:
    (
        platform,
        fuente,
        promo_ref,
        clave,
        tipo_codigo,
        nombre,
        inicio,
        fin,
        limite_aceptar,
        externo,
        listing_id,
        estado,
        moneda,
        precio_lista,
        precio_promo,
        precio_min,
        precio_max,
        precio_sugerido,
        descuento_pct,
        cargo_promocion,
        paga,
        plataforma_pct,
        vendedor_pct,
        stock_min,
        stock_max,
        ref_plataforma,
    ) = fila
    plataforma = str(platform)
    tipo = tipo_de(plataforma, tipo_codigo)  # type: ignore[arg-type]
    rango = Rango(
        minimo=_decimal(precio_min),
        maximo=_decimal(precio_max),
        sugerido=_decimal(precio_sugerido),
    )
    return OfertaPromo(
        plataforma=plataforma,  # type: ignore[arg-type]
        fuente=fuente,
        promo_ref=str(promo_ref),
        clave_oferta=str(clave or ""),
        tipo=tipo,
        nombre=nombre,
        inicio=inicio if isinstance(inicio, dt.datetime) else None,
        fin=fin if isinstance(fin, dt.datetime) else None,
        limite_aceptar=limite_aceptar if isinstance(limite_aceptar, dt.datetime) else None,
        externo=str(externo),
        listing_id=int(listing_id) if listing_id is not None else None,
        estado=estado,
        moneda=str(moneda) if moneda else moneda_de(plataforma),  # type: ignore[arg-type]
        precio_lista=_decimal(precio_lista),
        precio_promo=_decimal(precio_promo),
        rango=None if rango == Rango(None, None, None) else rango,
        descuento=_decimal(descuento_pct),
        cargo_promocion=_decimal(cargo_promocion),
        financiamiento=Financiamiento(
            paga=paga,
            plataforma_pct=_decimal(plataforma_pct),
            vendedor_pct=_decimal(vendedor_pct),
        ),
        stock_requerido=(stock_min, stock_max)
        if stock_min is not None and stock_max is not None
        else None,
        ref_plataforma=ref_plataforma,
    )


def _evaluacion_json(evaluacion: Evaluacion) -> dict:
    """La evaluacion en cadenas: el navegador nunca recibe un `float` de dinero."""
    return {
        "veredicto": evaluacion.veredicto,
        "motivo": evaluacion.motivo,
        "moneda": evaluacion.moneda,
        "precio_lista": _texto_decimal(evaluacion.precio_lista),
        "precio": _texto_decimal(evaluacion.precio),
        "descuento": _texto_decimal(evaluacion.descuento),
        "ganancia_hoy": _texto_decimal(evaluacion.ganancia_hoy),
        "ganancia_promo": _texto_decimal(evaluacion.ganancia_promo),
        "venta_extra": _texto_decimal(evaluacion.venta_extra),
        "reembolso": _texto_decimal(evaluacion.reembolso),
        "supuesto_reembolso": evaluacion.supuesto_reembolso,
        "cargo": _texto_decimal(evaluacion.cargo),
    }


def _evaluar(
    oferta: OfertaPromo,
    base: CuentaBase | SinCuenta | None,
    precio: Decimal | None,
    *,
    ahora: dt.datetime,
    umbral: Decimal,
) -> dict | None:
    if precio is None:
        return None
    try:
        evaluacion = evaluar(oferta, base, precio, umbral, ahora=ahora)
    except ValueError:
        # Una fila rara (cuenta de otra moneda, Regla 4) no puede tumbar la
        # pantalla con los botones dentro: esa fila se pinta sin cuenta.
        return None
    return _evaluacion_json(evaluacion)


def _nombres(conn: psycopg.Connection, listing_ids: list[int]) -> dict[int, dict]:
    if not listing_ids:
        return {}
    filas = conn.execute(_SQL_NOMBRES, (listing_ids,)).fetchall()
    return {
        int(fila[0]): {
            "nombre": fila[1] or fila[2] or fila[3],
            "sku": fila[2],
            "externo": fila[3],
        }
        for fila in filas
    }


def _producto(oferta: OfertaPromo, nombres: dict[int, dict]) -> dict:
    detalle = nombres.get(oferta.listing_id or 0, {})
    return {
        "nombre": detalle.get("nombre") or oferta.externo,
        "sku": detalle.get("sku") or oferta.externo,
        "externo": detalle.get("externo") or oferta.externo,
        "listing_id": oferta.listing_id,
    }


def _ultima_corrida(conn: psycopg.Connection, plataforma: Plataforma):
    return conn.execute(_SQL_ULTIMA_CORRIDA, (f"promos_{plataforma}",)).fetchone()


def _leido(corrida: tuple | None, *, ahora: dt.datetime) -> dict:
    if corrida is None:
        return {"sin_lectura": True, "terminada_en": None, "horas": None, "aviso": True}
    terminada = corrida[1] or corrida[0]
    if not isinstance(terminada, dt.datetime):
        return {"sin_lectura": True, "terminada_en": None, "horas": None, "aviso": True}
    edad = ahora - terminada
    horas = max(0, int(edad.total_seconds() // 3600))
    return {
        "sin_lectura": False,
        "terminada_en": terminada.isoformat(),
        "horas": horas,
        "aviso": edad > EDAD_AVISO,
    }


def _promociones(ofertas: list[OfertaPromo]) -> list[dict]:
    """Invitaciones abiertas (solo `es_invitacion`, candidatas) por promocion."""
    grupos: dict[str, dict] = {}
    for oferta in ofertas:
        if not es_invitacion(oferta.tipo) or oferta.estado != "candidata":
            continue
        grupo = grupos.setdefault(
            oferta.promo_ref,
            {
                "promo_ref": oferta.promo_ref,
                "nombre": oferta.nombre,
                "paga": oferta.financiamiento.paga,
                "plataforma_pct": _texto_decimal(oferta.financiamiento.plataforma_pct),
                "limite_aceptar": _iso(oferta.limite_aceptar),
                "ofertas": [],
            },
        )
        grupo["ofertas"].append(oferta)
    return list(grupos.values())


def carga_promociones(
    conn: psycopg.Connection,
    plataforma: Plataforma,
    *,
    ahora: dt.datetime | None = None,
    umbral: Decimal = UMBRAL_POR_DEFECTO,
) -> dict:
    """Todo lo que pintan `/promociones` y `GET /api/promos`, en cadenas."""
    if ahora is None:
        ahora = dt.datetime.now(dt.UTC)
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe incluir zona horaria")
    ofertas = fusionar([_oferta(fila) for fila in conn.execute(_SQL_VIGENTES, (plataforma,))])
    filas_productos = _filas_productos(conn, plataforma, ahora)
    listing_ids = sorted(
        {o.listing_id for o in ofertas if o.listing_id is not None}
        | {int(fila[0]) for fila in filas_productos}
    )
    cuentas = leer_cuentas_para_promos(conn, listing_ids, as_of=ahora)
    nombres = _nombres(conn, listing_ids)
    if plataforma == "meli":
        claves_ref = sorted(
            {
                oferta.externo
                for oferta in ofertas
                if oferta.estado == "candidata" and es_invitacion(oferta.tipo)
            }
        )
    else:
        claves_ref = sorted({str(fila[2]) for fila in filas_productos if fila[2]})
    referencias = precios_de_referencia(conn, plataforma, claves_ref, ahora)
    aceptadas_efectivas: set[tuple[str, str, str]] = set()
    if plataforma == "meli":
        for promo_ref, clave, externo in conn.execute(_SQL_ACEPTAR_EFECTIVO, (plataforma,)):
            aceptadas_efectivas.add((str(promo_ref), str(clave or ""), str(externo)))

    invitaciones = []
    for grupo in _promociones(ofertas):
        filas = []
        for oferta in grupo["ofertas"]:
            base = cuentas.get(oferta.listing_id or -1)
            rango = oferta.rango
            # `max_discounted_price` es el precio con el descuento MINIMO que
            # acepta la invitacion (el 5 % del diseno); `min_discounted_price`
            # es el mas bajo (el descuento maximo permitido, 60-80 %). La caja
            # «descuento minimo» evalua el primero, como el prototipo.
            precio_descuento_minimo = rango.maximo if rango else None
            filas.append(
                {
                    "producto": _producto(oferta, nombres),
                    "estado": oferta.estado,
                    "clave_oferta": oferta.clave_oferta,
                    "tipo": oferta.tipo.codigo,
                    "externo": oferta.externo,
                    "precio_lista": _texto_decimal(oferta.precio_lista),
                    "precio_sugerido": _texto_decimal(rango.sugerido if rango else None),
                    "precio_sugerido_write": _texto_literal(rango.sugerido if rango else None),
                    "precio_minimo": _texto_decimal(precio_descuento_minimo),
                    "precio_rango_min": _texto_literal(rango.minimo if rango else None),
                    "precio_rango_max": _texto_literal(rango.maximo if rango else None),
                    "precio_referencia": _texto_decimal(
                        referencias.get(oferta.externo, (None, None))[0]
                    ),
                    "se_puede_aplicar": oferta.tipo.se_puede_aplicar,
                    "aplicada_esperando": (
                        oferta.promo_ref,
                        oferta.clave_oferta,
                        oferta.externo,
                    )
                    in aceptadas_efectivas,
                    "evaluacion_sugerido": _evaluar(
                        oferta,
                        base,
                        rango.sugerido if rango else None,
                        ahora=ahora,
                        umbral=umbral,
                    ),
                    "evaluacion_minimo": _evaluar(
                        oferta,
                        base,
                        precio_descuento_minimo,
                        ahora=ahora,
                        umbral=umbral,
                    ),
                }
            )
        invitaciones.append(
            {
                "promo_ref": grupo["promo_ref"],
                "nombre": grupo["nombre"],
                "paga": grupo["paga"],
                "plataforma_pct": grupo["plataforma_pct"],
                "limite_aceptar": grupo["limite_aceptar"],
                "ofertas": filas,
            }
        )

    corriendo = []
    for oferta in ofertas:
        if oferta.estado not in ("activa", "pendiente"):
            continue
        base = cuentas.get(oferta.listing_id or -1)
        corriendo.append(
            {
                "producto": _producto(oferta, nombres),
                "nombre": oferta.nombre,
                "tipo": oferta.tipo.codigo,
                "tipo_etiqueta": oferta.tipo.etiqueta,
                "fuente": oferta.fuente,
                "se_puede_aplicar": oferta.tipo.se_puede_aplicar,
                "promo_ref": oferta.promo_ref,
                "clave_oferta": oferta.clave_oferta,
                "externo": oferta.externo,
                "estado": oferta.estado,
                "es_invitacion": es_invitacion(oferta.tipo),
                "paga": oferta.financiamiento.paga,
                "plataforma_pct": _texto_decimal(oferta.financiamiento.plataforma_pct),
                "precio_lista": _texto_decimal(oferta.precio_lista),
                "precio_promo": _texto_decimal(oferta.precio_promo),
                "inicio": _iso(oferta.inicio),
                "fin": _iso(oferta.fin),
                "evaluacion": _evaluar(
                    oferta, base, oferta.precio_promo, ahora=ahora, umbral=umbral
                ),
            }
        )

    productos = [_producto_simulador(fila, cuentas) for fila in filas_productos]
    productos = [p for p in productos if p is not None]
    total_productos = _total_productos(conn, plataforma, ahora)
    for producto in productos:
        clave = producto["externo"] if plataforma == "meli" else producto["sku"]
        producto["precio_referencia"] = _texto_decimal(referencias.get(clave, (None, None))[0])
    supuesto = any(
        (fila["evaluacion_sugerido"] or {}).get("supuesto_reembolso")
        or (fila["evaluacion_minimo"] or {}).get("supuesto_reembolso")
        for grupo in invitaciones
        for fila in grupo["ofertas"]
    ) or any((fila["evaluacion"] or {}).get("supuesto_reembolso") for fila in corriendo)
    return {
        "plataforma": plataforma,
        "invitaciones": invitaciones,
        "corriendo": corriendo,
        "productos": productos,
        "productos_total": total_productos,
        "supuesto_conservador": supuesto,
        "leido": _leido(_ultima_corrida(conn, plataforma), ahora=ahora),
    }


def _filas_productos(conn: psycopg.Connection, plataforma: Plataforma, ahora: dt.datetime):
    return conn.execute(
        _SQL_PRODUCTOS,
        (plataforma, ahora, ahora - EDAD_MAXIMA, LIMITE_SIMULADOR),
    ).fetchall()


def _total_productos(conn: psycopg.Connection, plataforma: Plataforma, ahora: dt.datetime) -> int:
    fila = conn.execute(
        _SQL_TOTAL_PRODUCTOS,
        (plataforma, ahora, ahora - EDAD_MAXIMA),
    ).fetchone()
    return int(fila[0]) if fila is not None and fila[0] is not None else 0


def _plataforma_del_listing(conn: psycopg.Connection, listing_id: int) -> str | None:
    fila = conn.execute(_SQL_PLATAFORMA_LISTING, (listing_id,)).fetchone()
    return str(fila[0]) if fila is not None and fila[0] is not None else None


def _producto_simulador(fila: tuple, cuentas: dict) -> dict | None:
    listing_id, nombre, sku, externo = fila
    cid = int(listing_id)
    base = cuentas.get(cid)
    if not isinstance(base, CuentaBase):
        return None
    return {
        "listing_id": cid,
        "nombre": nombre or sku or externo,
        "sku": sku or externo,
        "externo": externo,
        "moneda": base.moneda,
        "precio_lista": _texto_decimal(base.precio),
    }


def _oferta_simulada(
    plataforma: Plataforma,
    lista: Decimal,
    descuento_pct: Decimal,
    cargo: Decimal | None,
) -> OfertaPromo:
    usa_cupon = plataforma != "meli" and cargo is not None and cargo > 0
    tipo = tipo_de(plataforma, "COUPON" if usa_cupon else "PRICE_DISCOUNT")
    return OfertaPromo(
        plataforma=plataforma,
        fuente="amazon_listings" if plataforma != "meli" else "por_publicacion",
        promo_ref=tipo.codigo,
        clave_oferta="",
        tipo=tipo,
        nombre=tipo.etiqueta,
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="",
        listing_id=None,
        estado="candidata",
        moneda=moneda_de(plataforma),
        precio_lista=lista,
        precio_promo=None,
        rango=None,
        descuento=descuento_pct / Decimal(100),
        cargo_promocion=cargo if tipo.cargo == "por_unidad" else None,
        financiamiento=Financiamiento(
            paga=tipo.paga_por_defecto,
            plataforma_pct=None,
            vendedor_pct=None,
        ),
        stock_requerido=None,
        ref_plataforma=None,
    )


def simula(
    conn: psycopg.Connection,
    plataforma: Plataforma,
    listing_id: int,
    descuento_pct: Decimal,
    *,
    cargo: Decimal | None = None,
    ahora: dt.datetime | None = None,
    umbral: Decimal = UMBRAL_POR_DEFECTO,
) -> dict:
    """Recalcula en memoria el descuento de un producto; no guarda nada."""
    if ahora is None:
        ahora = dt.datetime.now(dt.UTC)
    if ahora.tzinfo is None:
        raise ValueError("ahora debe incluir zona horaria")
    if not (0 < descuento_pct < 100):
        raise ValueError("descuento_pct debe estar entre 0 y 100 sin incluirlos")
    if cargo is not None and cargo < 0:
        raise ValueError("cargo no puede ser negativo")
    # El simulador pide un producto de ESTA plataforma: un listing_id de MeLi
    # con plataforma=amazon_us no se evalua con otra moneda ni otra cuenta.
    if _plataforma_del_listing(conn, listing_id) != plataforma:
        raise ValueError(f"el producto {listing_id} no es de la plataforma {plataforma}")
    cuentas = leer_cuentas_para_promos(conn, [listing_id], as_of=ahora)
    base = cuentas.get(listing_id)
    if isinstance(base, CuentaBase) and base.moneda != moneda_de(plataforma):
        raise ValueError(
            f"la cuenta del producto {listing_id} esta en {base.moneda}"
            f" y {plataforma} usa {moneda_de(plataforma)}: monedas distintas"
        )
    detalle = _nombres(conn, [listing_id]).get(listing_id, {})
    salida = {
        "plataforma": plataforma,
        "listing_id": listing_id,
        "producto": detalle.get("nombre") or detalle.get("externo"),
        "moneda": moneda_de(plataforma),
        "precio_lista": None,
        "precio": None,
        "descuento_pct": str(descuento_pct),
        "cargo": _texto_decimal(cargo),
        "evaluacion": None,
    }
    if not isinstance(base, CuentaBase):
        salida["evaluacion"] = _evaluacion_json(
            evaluar(
                _oferta_simulada(plataforma, Decimal(1), descuento_pct, cargo),
                base,
                Decimal(1),
                umbral,
                ahora=ahora,
            )
        )
        return salida
    lista = base.precio
    precio = (lista * (Decimal(100) - descuento_pct) / Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    oferta = _oferta_simulada(plataforma, lista, descuento_pct, cargo)
    salida["precio_lista"] = _texto_decimal(lista)
    salida["precio"] = _texto_decimal(precio)
    salida["evaluacion"] = _evaluar(oferta, base, precio, ahora=ahora, umbral=umbral)
    return salida
