"""Proyeccion S5 de estimacion: serializer puro + attach batch de lectura.

GET catalogo/evaluacion no recalculan. Overlay de frescura vive en el reader.
detalle siempre esta en el sobre: None si estado==disponible o si el
resultado congelado no trae contribucion ni contribucion_pct.

Procedencia de componentes: solo campos reales.
- `fuente` persistida o, si falta, desde refs del reader (oferta /
  product_fees / sku_cost / politica:{label}).
- `fecha` persistida -> `fecha_fuente` (p.ej. FX).
- refs del reader rellenan fecha_fuente, observed_at y vigencia cuando
  el JOIN las trae.
- `estado` solo si viene en el componente; nunca se inventa desde pertenencia.
- `pertenencia` renombra `pertenece_a_total`.
unidad del escenario = "1" (acta 0.3: una unidad vendible por listing).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from app.estimacion_reader import (
    FUENTE_OFERTA,
    FUENTE_POLITICA,
    FUENTE_PRODUCT_FEES,
    FUENTE_SKU_COST,
    MargenVigente,
    ProcedenciaRefs,
    leer_margenes_vigentes,
)
from app.estimacion_venta import porcentaje_sobre_precio_articulo

# Acta 0.3 / spec S1: un listing modela una unidad vendible; no hay kits.
UNIDAD_ESCENARIO_V1 = "1"

_CLAVES_ESCENARIO = (
    "unidad",
    "canal",
    "fecha_valoracion",
    "version_formula",
    "version_politica",
)


def _str_o_none(valor: Any) -> str | None:
    return str(valor) if valor is not None else None


def _iso_o_none(valor: datetime | date | None) -> str | None:
    if valor is None:
        return None
    return valor.isoformat()


def _sobre_ausente() -> dict:
    return {
        "estado": "incompleta",
        "motivos": ["escenario_ausente"],
        "snapshot_id": None,
        "escenario": {
            "unidad": UNIDAD_ESCENARIO_V1,
            "canal": None,
            "fecha_valoracion": None,
            "version_formula": None,
            "version_politica": None,
            "precio_incluye_iva": None,
        },
        "moneda": None,
        "contribucion": None,
        "contribucion_pct": None,
        "base_porcentaje": "ingreso_normalizado",
        "componentes": [],
        "exclusiones": [],
        "detalle": None,
    }


def _pertenencia(raw: dict[str, Any]) -> bool | None:
    if "pertenencia" in raw:
        return raw.get("pertenencia")
    if "pertenece_a_total" in raw:
        return raw.get("pertenece_a_total")
    return None


def _fecha_fuente_persistida(raw: dict[str, Any]) -> str | None:
    if raw.get("fecha_fuente") is not None:
        return _str_o_none(raw.get("fecha_fuente"))
    if raw.get("fecha") is not None:
        return _str_o_none(raw.get("fecha"))
    return None


def _es_precio(nombre: str) -> bool:
    return nombre in ("precio_bruto", "ingreso_normalizado")


def _es_fee(nombre: str) -> bool:
    return nombre == "fee_total" or nombre.startswith("fee")


def _es_costo(nombre: str) -> bool:
    return nombre.startswith("costo")


def _es_politica_comp(nombre: str) -> bool:
    return nombre in ("isr", "logistica", "retencion_iva", "retencion_iva_conciliacion")


def _fuente_desde_refs(nombre: str, refs: ProcedenciaRefs | None) -> str | None:
    """Fuente verificable solo si el JOIN del reader trajo la ref."""
    if refs is None:
        return None
    if _es_precio(nombre) and refs.oferta_fetched_at is not None:
        return FUENTE_OFERTA
    if _es_fee(nombre) and refs.fee_fees_estimated_at is not None:
        return FUENTE_PRODUCT_FEES
    if _es_costo(nombre) and refs.costo_valid_from is not None:
        return FUENTE_SKU_COST
    if _es_politica_comp(nombre) and refs.politica_valid_from is not None:
        if refs.politica_label:
            return f"{FUENTE_POLITICA}:{refs.politica_label}"
        return FUENTE_POLITICA
    return None


def _procedencia_componente(
    raw: dict[str, Any], refs: ProcedenciaRefs | None
) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    """fuente, fecha_fuente, observed_at, vigencia, estado — sin inventar."""
    fuente = raw.get("fuente")
    if fuente is None:
        fuente = _fuente_desde_refs(raw.get("nombre") or "", refs)
    fecha_fuente = _fecha_fuente_persistida(raw)
    observed_at = _str_o_none(raw.get("observed_at"))
    vigencia = _str_o_none(raw.get("vigencia"))
    estado = _str_o_none(raw.get("estado"))
    nombre = raw.get("nombre") or ""
    if refs is None:
        return fuente, fecha_fuente, observed_at, vigencia, estado
    if _es_precio(nombre):
        if fecha_fuente is None:
            fecha_fuente = _iso_o_none(refs.oferta_fetched_at)
        if observed_at is None:
            observed_at = _iso_o_none(refs.oferta_observed_at)
    elif _es_fee(nombre):
        if fecha_fuente is None:
            fecha_fuente = _iso_o_none(refs.fee_fees_estimated_at)
        if observed_at is None:
            observed_at = _iso_o_none(refs.fee_observed_at)
    elif _es_costo(nombre):
        if vigencia is None:
            vigencia = _iso_o_none(refs.costo_valid_from)
    elif _es_politica_comp(nombre):
        if vigencia is None:
            vigencia = _iso_o_none(refs.politica_valid_from)
    return fuente, fecha_fuente, observed_at, vigencia, estado


def _componente_s5(raw: dict[str, Any], margen: MargenVigente) -> dict[str, Any]:
    fuente, fecha_fuente, observed_at, vigencia, estado = _procedencia_componente(
        raw, margen.procedencia
    )
    return {
        "nombre": raw["nombre"],
        "importe_original": _str_o_none(raw.get("importe_original")),
        "moneda_original": raw.get("moneda_original"),
        "importe_normalizado": _str_o_none(raw.get("importe_normalizado")),
        "moneda_normalizada": raw.get("moneda_normalizada"),
        "fuente": fuente,
        "fecha_fuente": fecha_fuente,
        "observed_at": observed_at,
        "vigencia": vigencia,
        "estado": estado,
        "pertenencia": _pertenencia(raw),
    }


def _detalle_opcional(margen: MargenVigente, disponible: bool) -> dict[str, Any] | None:
    if disponible:
        return None
    resultado = (margen.canonical_input or {}).get("resultado") or {}
    contribucion = resultado.get("contribucion")
    contribucion_pct = resultado.get("contribucion_pct")
    if contribucion is None and contribucion_pct is None:
        return None
    return {
        "contribucion": _str_o_none(contribucion),
        "contribucion_pct": _str_o_none(_pct_sobre_precio_articulo(margen, contribucion_pct)),
        "estado": resultado.get("estado"),
    }


def _importe_de(componentes: list, nombre: str) -> Decimal | None:
    """`importe_normalizado` de un componente del sobre, o None."""
    for componente in componentes:
        if not isinstance(componente, dict) or componente.get("nombre") != nombre:
            continue
        valor = componente.get("importe_normalizado")
        if valor is None:
            return None
        try:
            return Decimal(str(valor))
        except (InvalidOperation, TypeError, ValueError):
            return None
    return None


def _pct_sobre_precio_articulo(margen: MargenVigente, pct: Any) -> Decimal | None:
    """El porcentaje del sobre en la base del ACoS: precio del articulo.

    En US el porcentaje guardado divide entre el ingreso normalizado, que suma
    el envio que paga el cliente (Bloque B); solo con ese componente se pasa a
    la base del precio. Sin el (MX, MeLi, US con envio 0) queda igual, y sin
    precio positivo queda None.
    """
    if pct is None:
        return None
    try:
        valor = pct if isinstance(pct, Decimal) else Decimal(str(pct))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if margen.formula_version != "S4":
        return valor
    envio = _importe_de(margen.componentes, "envio_cobrado")
    if envio is None:
        return valor
    precio = _importe_de(margen.componentes, "precio_bruto")
    if precio is None or precio <= 0:
        return None
    return porcentaje_sobre_precio_articulo(valor, precio, envio)


def _precio_incluye_iva(margen: MargenVigente | None) -> bool | None:
    """Si la politica vigente dice que el precio publicado trae impuestos (MX si, US no)."""
    settings = margen.procedencia.politica_settings if margen and margen.procedencia else None
    if not isinstance(settings, dict):
        return None
    valor = settings.get("precio_incluye_iva")
    return valor if isinstance(valor, bool) else None


def proyeccion_s5(margen: MargenVigente | None) -> dict:
    """MargenVigente -> sobre S5. Sin IO. Sin recalculo."""
    if margen is None:
        return _sobre_ausente()
    disponible = margen.situacion == "vigente"
    motivos = list(margen.motivos)
    if margen.situacion == "vencido":
        estado = "vencido"
    elif margen.cambio is not None:
        estado = "desactualizada"
        motivos = [f"cambio_{margen.cambio}", *motivos]
    else:
        estado = margen.estado
    fecha = margen.valoracion_date
    base_porcentaje = "precio_bruto" if margen.formula_version == "S4" else "ingreso_normalizado"
    pct = _pct_sobre_precio_articulo(margen, margen.contribucion_pct) if disponible else None
    return {
        "estado": estado,
        "motivos": motivos,
        "snapshot_id": margen.escenario_id,
        "escenario": {
            "unidad": UNIDAD_ESCENARIO_V1,
            "canal": margen.canal,
            "fecha_valoracion": fecha.isoformat() if fecha is not None else None,
            "version_formula": margen.formula_version,
            "version_politica": margen.politica_version_id,
            "precio_incluye_iva": _precio_incluye_iva(margen),
        },
        "moneda": margen.moneda if disponible else None,
        "contribucion": _str_o_none(margen.contribucion) if disponible else None,
        "contribucion_pct": _str_o_none(pct),
        "base_porcentaje": base_porcentaje,
        "componentes": [_componente_s5(c, margen) for c in margen.componentes],
        "exclusiones": list(margen.exclusiones),
        "detalle": _detalle_opcional(margen, disponible),
    }


def adjuntar_estimaciones(
    conn: psycopg.Connection,
    listing_ids: list[int],
    *,
    as_of: datetime,
) -> dict[int, dict]:
    """Un as_of tz-aware; el margen vigente de cada publicacion."""
    if as_of.tzinfo is None:
        raise ValueError("as_of debe incluir zona horaria")
    margenes = leer_margenes_vigentes(conn, listing_ids, as_of=as_of)
    return {lid: proyeccion_s5(margenes.get(lid)) for lid in listing_ids}
