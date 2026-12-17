"""Orquestacion SQL y envio Telegram de los avisos del motor de precios.

Extraido de `app/notifica.py` en Fase 3.1 para desacoplar las 17 queries y
sellados de `precio_*` del transporte generico de Telegram.
"""

from __future__ import annotations

import datetime as dt
import logging

import httpx

from app import notifica
from app.precio_avisos_texto import (
    CLAVE_PRECIO_AVISO_DIAS,
    FRASEO_TIPO_PRECIO,
    TIPOS_PRECIO,
    TIPOS_PRECIO_GRUPO,
    TIPOS_PRECIO_PRODUCTO,
    TIPOS_PRECIO_SELLADOS,
    TOPE_SKUS_PRECIO,
    CambioErrorPrecio,
    CohortePrecio,
    CompuertaPrecio,
    CorridaFallidaPrecio,
    CorteErroresPrecio,
    GrupoPrecio,
    HuerfanaPrecio,
    ProductoPrecio,
    ResumenDiarioPrecio,
    ReversaPrecio,
    _es_plataforma_amazon,
    aviso_precio_cambio_error,
    aviso_precio_cohorte,
    aviso_precio_compuerta,
    aviso_precio_corrida_fallida,
    aviso_precio_corte_errores,
    aviso_precio_grupo,
    aviso_precio_huerfana,
    aviso_precio_producto,
    aviso_precio_resumen,
    aviso_precio_reversa,
    flanco_nuevos,
    flanco_umbral,
    validar_precio_aviso_dias,
)
from app.redaction import install_scrub_filter, scrub

__all__ = [
    "CLAVE_PRECIO_AVISO_DIAS",
    "FRASEO_TIPO_PRECIO",
    "TIPOS_PRECIO",
    "TIPOS_PRECIO_GRUPO",
    "TIPOS_PRECIO_PRODUCTO",
    "TIPOS_PRECIO_SELLADOS",
    "TOPE_PRODUCTO_PRECIO",
    "TOPE_SKUS_PRECIO",
    "CambioErrorPrecio",
    "CohortePrecio",
    "CompuertaPrecio",
    "CorridaFallidaPrecio",
    "CorteErroresPrecio",
    "GrupoPrecio",
    "HuerfanaPrecio",
    "ProductoPrecio",
    "ResumenDiarioPrecio",
    "ReversaPrecio",
    "_es_plataforma_amazon",
    "avisar_corrida_fallida",
    "avisar_precio",
    "aviso_precio_cambio_error",
    "aviso_precio_cohorte",
    "aviso_precio_compuerta",
    "aviso_precio_corrida_fallida",
    "aviso_precio_corte_errores",
    "aviso_precio_grupo",
    "aviso_precio_huerfana",
    "aviso_precio_producto",
    "aviso_precio_resumen",
    "aviso_precio_reversa",
    "flanco_nuevos",
    "flanco_umbral",
    "notifica_precio",
    "validar_precio_aviso_dias",
]

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

_FAMILIA_POR_TIPO_PRECIO = {
    "no_evaluado": (GrupoPrecio,),
    "goal_inalcanzable": (GrupoPrecio,),
    "frenado": (GrupoPrecio,),
    "no_confirmado": (ProductoPrecio, GrupoPrecio),
    "buy_box_perdida": (ProductoPrecio, GrupoPrecio),
    "huerfana_sin_patch": (HuerfanaPrecio,),
    "resumen_diario": (ResumenDiarioPrecio,),
    "compuerta": (CompuertaPrecio,),
    "cambio_error": (CambioErrorPrecio,),
    "corte_errores": (CorteErroresPrecio,),
    "reversa": (ReversaPrecio,),
    "cohorte": (CohortePrecio,),
    "corrida_fallida": (CorridaFallidaPrecio,),
}


def _construye_aviso_precio(payload) -> str:
    """Despacho explicito por familia (resuelve funciones en el modulo para
    permitir monkeypatch en pruebas, sin `globals()`)."""
    if isinstance(payload, GrupoPrecio):
        return aviso_precio_grupo(payload)
    if isinstance(payload, ProductoPrecio):
        return aviso_precio_producto(payload)
    if isinstance(payload, HuerfanaPrecio):
        return aviso_precio_huerfana(payload)
    if isinstance(payload, ResumenDiarioPrecio):
        return aviso_precio_resumen(payload)
    if isinstance(payload, CompuertaPrecio):
        return aviso_precio_compuerta(payload)
    if isinstance(payload, CambioErrorPrecio):
        return aviso_precio_cambio_error(payload)
    if isinstance(payload, CorteErroresPrecio):
        return aviso_precio_corte_errores(payload)
    if isinstance(payload, ReversaPrecio):
        return aviso_precio_reversa(payload)
    if isinstance(payload, CohortePrecio):
        return aviso_precio_cohorte(payload)
    if isinstance(payload, CorridaFallidaPrecio):
        return aviso_precio_corrida_fallida(payload)
    raise AssertionError(f"familia de aviso sin builder: {type(payload).__name__}")


TIPOS_PRECIO_TELEGRAM_URGENTES = frozenset(
    {
        "no_confirmado",
        "huerfana_sin_patch",
        "compuerta",
        "cambio_error",
        "corte_errores",
        "corrida_fallida",
    }
)


def notifica_precio(tipo: str, payload, *, transport: httpx.BaseTransport | None = None) -> bool:
    """UNICO sender de avisos de precio (S7; S.6 suma los seis de U). `tipo`
    elige el builder y el `payload` debe ser de su familia; tipo o familia
    desconocidos -> warning + False. Solo los tipos de fallo/urgencia en
    `TIPOS_PRECIO_TELEGRAM_URGENTES` se envian a Telegram; el resto vive en
    Orbit (`/precios`) y devuelve True sin enviar. Canal deshabilitado -> True;
    cualquier excepcion -> warning con scrub + False; jamas levanta."""
    try:
        esperados = _FAMILIA_POR_TIPO_PRECIO.get(tipo)
        if esperados is None:
            logger.warning("telegram: tipo de aviso de precio desconocido: %s", scrub(str(tipo)))
            return False
        if not isinstance(payload, esperados):
            logger.warning(
                "telegram: payload de aviso de precio no es %s para %s",
                "/".join(e.__name__ for e in esperados),
                scrub(str(tipo)),
            )
            return False
        if payload.tipo != tipo:
            logger.warning(
                "telegram: payload de aviso de precio tipo %s no coincide con %s",
                scrub(str(payload.tipo)),
                scrub(str(tipo)),
            )
            return False
        if tipo not in TIPOS_PRECIO_TELEGRAM_URGENTES:
            return True
        if not notifica.canal_activo():
            return True
        return notifica._envia_texto(_construye_aviso_precio(payload), transport=transport)
    except Exception as exc:
        logger.warning("telegram: fallo armando el aviso de precio: %s", scrub(str(exc)))
        return False


_SQL_PRECIO_FRENADO_NOCONF_DIA = """
SELECT d.listing_id, l.seller_sku, l.external_id
  FROM precio_decision d JOIN listing l
    ON l.id = d.listing_id AND l.platform = d.platform
 WHERE d.platform = %s AND d.decision_date = %s
   AND d.resultado = 'frenado' AND d.motivo = 'no_confirmado'
 ORDER BY d.listing_id
"""

_SQL_PRECIO_ULTIMO_NOCONF = """
SELECT c.precio_antes, c.precio_antes_currency,
       c.precio_despues, c.precio_despues_currency
  FROM precio_cambio c
 WHERE c.listing_id = %s AND c.platform = %s
   AND c.estado = 'no_confirmado' AND c.aplicado AND NOT c.es_reversa
 ORDER BY c.id DESC LIMIT 1
"""

TOPE_PRODUCTO_PRECIO = 5


def _enviar_productos_precio_con_tope(tipo: str, motivo: str, piezas: list) -> int:
    enviados = 0
    for item in piezas[:TOPE_PRODUCTO_PRECIO]:
        try:
            if notifica_precio(tipo, item):
                enviados += 1
        except Exception as exc:
            logger.warning(
                "telegram: fallo avisando producto de precio %s: %s",
                scrub(str(tipo)),
                scrub(str(exc)),
            )
    resto = piezas[TOPE_PRODUCTO_PRECIO:]
    if resto:
        try:
            skus = tuple(s for s in ((p.sku or p.asin) for p in resto[:TOPE_SKUS_PRECIO]) if s)
            grupo = GrupoPrecio(resto[0].platform, tipo, motivo, len(resto), skus)
            if notifica_precio(tipo, grupo):
                enviados += 1
        except Exception as exc:
            logger.warning(
                "telegram: fallo avisando resto agrupado de precio %s: %s",
                scrub(str(tipo)),
                scrub(str(exc)),
            )
    return enviados


def _avisar_noconf_precio(conn, platform: str, hoy, ayer) -> int:
    try:
        nc_hoy = {
            r[0]: r
            for r in conn.execute(_SQL_PRECIO_FRENADO_NOCONF_DIA, (platform, hoy)).fetchall()
        }
        nc_ayer = {
            r[0] for r in conn.execute(_SQL_PRECIO_FRENADO_NOCONF_DIA, (platform, ayer)).fetchall()
        }
    except Exception as exc:
        logger.warning("telegram: fallo avisando no confirmados de precio: %s", scrub(str(exc)))
        return 0
    piezas = []
    for lid in flanco_nuevos(sorted(nc_hoy), sorted(nc_ayer)):
        try:
            _lid, sku, asin = nc_hoy[lid]
            ult = conn.execute(_SQL_PRECIO_ULTIMO_NOCONF, (lid, platform)).fetchone()
            if ult is None:
                continue
            antes, mon_antes, despues, mon_despues = ult
            moneda = mon_despues or mon_antes
            piezas.append(
                ProductoPrecio(
                    platform,
                    "no_confirmado",
                    sku,
                    asin,
                    str(antes) if antes is not None else None,
                    str(despues) if despues is not None else None,
                    str(moneda) if moneda else None,
                    "no_confirmado",
                    "no_confirmado",
                )
            )
        except Exception as exc:
            logger.warning(
                "telegram: fallo avisando no confirmado de precio %s: %s",
                scrub(str(lid)),
                scrub(str(exc)),
            )
    return _enviar_productos_precio_con_tope("no_confirmado", "no_confirmado", piezas)


def _avisar_huerfana_precio(platform: str, resumen) -> int:
    try:
        huerfanas = resumen.huerfanas or 0
        if huerfanas > 0:
            huerfana = HuerfanaPrecio(platform, int(huerfanas))
            if notifica_precio("huerfana_sin_patch", huerfana):
                return 1
        return 0
    except Exception as exc:
        logger.warning("telegram: fallo avisando huerfanas de precio: %s", scrub(str(exc)))
        return 0


_SQL_CORRIDA_CERRADA_HOY = """
SELECT id FROM precio_corrida
 WHERE platform = %s AND fecha = %s AND estado = 'cerrada'
 ORDER BY id DESC LIMIT 1
"""

_SQL_MEDICIONES_CON_CAUSA = """
SELECT canal, causa, medidas, nuevas, insumo, detalle
  FROM precio_compuerta_medicion
 WHERE corrida_id = %s AND causa IS NOT NULL
 ORDER BY canal
"""

_SQL_COMPUERTA_YA_AVISADA = """
SELECT 1 FROM precio_compuerta_medicion
 WHERE platform = %s AND fecha = %s AND canal = %s AND causa = %s
   AND avisada_at IS NOT NULL
 LIMIT 1
"""

_SQL_SELLAR_AVISADA = (
    "UPDATE precio_compuerta_medicion SET avisada_at = now() WHERE corrida_id = %s AND canal = %s"
)


def _corrida_cerrada_hoy(conn, platform: str, hoy):
    fila = conn.execute(_SQL_CORRIDA_CERRADA_HOY, (platform, hoy)).fetchone()
    return fila[0] if fila is not None else None


def _avisar_compuerta_precio(conn, platform: str, hoy) -> int:
    try:
        corrida = _corrida_cerrada_hoy(conn, platform, hoy)
        if corrida is None:
            return 0
        filas = conn.execute(_SQL_MEDICIONES_CON_CAUSA, (corrida,)).fetchall()
    except Exception as exc:
        logger.warning("telegram: fallo avisando compuerta de precio: %s", scrub(str(exc)))
        return 0
    enviados = 0
    for canal, causa, medidas, nuevas, insumo, detalle in filas:
        try:
            ya = conn.execute(_SQL_COMPUERTA_YA_AVISADA, (platform, hoy, canal, causa)).fetchone()
            if ya is not None:
                continue
            aviso = CompuertaPrecio(
                platform, hoy, canal, causa, medidas, nuevas, insumo, detalle or ""
            )
            if not notifica.canal_activo():
                continue
            if notifica_precio("compuerta", aviso):
                conn.execute(_SQL_SELLAR_AVISADA, (corrida, canal))
                enviados += 1
        except Exception as exc:
            logger.warning(
                "telegram: fallo avisando compuerta de precio %s: %s",
                scrub(f"{canal}/{causa}"),
                scrub(str(exc)),
            )
    return enviados


def avisar_precio(conn, platform: str, hoy, resumen) -> int:
    """Gancho `avisar` de la corrida A.5 (`correr(..., avisar=...)` lo llama
    con `(conn, platform, hoy, resumen)` una vez al final, fail-silent).
    Solo envia a Telegram avisos de fallo o freno de emergencia: `no_confirmado`,
    `huerfana_sin_patch` y `compuerta`. El resumen diario y los avisos operativos
    (`no_evaluado`, `goal_inalcanzable`, `frenado`, `buy_box_perdida`) viven en
    Orbit (`/precios`). Devuelve cuantos avisos salieron; jamas levanta.

    B2: `no_confirmado` solo corre si la corrida persistio >= 1 decision
    (`resumen.decisiones > 0`): una reejecucion sin decisiones no reenvia.
    Residuo declarado (r2): una segunda corrida del mismo dia que persiste
    >= 1 decision nueva reenvia los `no_confirmado` nuevos del dia.

    S.6: `compuerta` va FUERA de la guarda B2 (el repaso no-op reintenta lo
    fallido); el que no repite es el sello `avisada_at`.
    """
    try:
        from app.db import settings_vigentes

        settings = settings_vigentes(conn)
        if settings is None:
            return 0
        ayer = hoy - dt.timedelta(days=1)
        enviados = 0
        if resumen.decisiones > 0:
            enviados += _avisar_noconf_precio(conn, platform, hoy, ayer)
        enviados += _avisar_huerfana_precio(platform, resumen)
        enviados += _avisar_compuerta_precio(conn, platform, hoy)
        return enviados
    except Exception as exc:
        logger.warning("telegram: fallo armando los avisos de precio: %s", scrub(str(exc)))
        return 0


def avisar_corrida_fallida(platform: str, exc: BaseException) -> bool:
    """ARREGLOS 03 P-B: la corrida de precios de `platform` se cayo (o ni
    siquiera pudo abrir la plataforma). Un aviso `corrida_fallida` con el
    dia UTC de hoy y el NOMBRE de la clase del error como motivo."""
    try:
        aviso = CorridaFallidaPrecio(
            platform=str(platform),
            dia=dt.datetime.now(dt.UTC).date(),
            motivo=type(exc).__name__,
        )
        return notifica_precio(aviso.tipo, aviso)
    except Exception as fallo:
        logger.warning("telegram: fallo avisando corrida fallida de precio: %s", scrub(str(fallo)))
        return False
