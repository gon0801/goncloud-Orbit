"""Escrituras de promociones: reglas de Mercado Libre, envio y modo.

PROMOCIONES 01 P6 (Mercado Libre) y P7 (precio rebajado de Amazon). Un solo
camino (Regla 1), con `app/promos/libro.py` como unico escritor de
`promo_accion`:

1. Un clic de David crea la fila `pendiente` (`crea_aceptar` / `crea_salir`
   para MeLi; `crea_aceptar_amazon` / `crea_salir_amazon` para Amazon) con
   INSERT + COMMIT ANTES de tocar la red.
2. `aplicar_accion(conn, accion_id)` manda la operacion por la puerta sellada
   (`app/meli/promo_write_client.py` o `app/promos/amazon_escritura.py`) y
   sella el acuse. Si el proceso muere entre 1 y 2, la fila queda `pendiente`
   y la lectura la cierra como huerfana a los 5 minutos.
3. `cerrar_acciones_por_observacion(conn, run_id)` (MeLi) y
   `cerrar_acciones_amazon_por_observacion(conn, run_id)` (Amazon) juzgan la
   ULTIMA accion efectiva de cada oferta.

Permisos (seccion 8 del diseno): "Aplicar" solo con el modo `live`; "Salir"
funciona en `off` y en `live` (Regla 7). Para Amazon, "Salir" es el `merge`
con `discounted_price: null` y pasa por el permiso de reversa de
`SpapiWriteClient`. El modo vive en `config_version.settings` bajo
`promos_escritura` y su unico escritor es `config_write.guarda_config`.

Regla 4: los precios son `Decimal`, nunca `float`; la moneda de la plataforma
sale de `moneda_de` (una sola fuente).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import psycopg

from app.config_write import guarda_config, lock_config_version
from app.db import tx_durable
from app.etiquetas import etiqueta
from app.meli.promo_write_client import AcusePromo, MeliPromoWriteClient
from app.promos.acciones_amazon import envia_amazon
from app.promos.amazon_escritura import AcuseAmazon
from app.promos.libro import (
    PLATAFORMAS_AMAZON,
    Accion,
    AccionDesconocida,
    AccionDuplicada,
    AccionNoPermitida,
    AccionYaSellada,
    Alta,
    Corrida,
    EsperandoConfirmacion,
    OfertaDesconocida,
    PrecioFueraDeRango,
    Veredicto,
    ahora_utc,
    cierra_por_corrida,
    firma_de,
    lee_accion,
    modo_actual,
    registra,
    sella,
)
from app.promos.modelo import (
    TEXTO_TIPO_NO_APLICABLE,
    Plataforma,
    moneda_de,
    tipo_de,
    valida_tope,
)
from app.promos.modo_config import PLATAFORMAS_PROMOS_ESCRITURA, modo_promos_escritura
from app.promos.referencia import SinReferencia, precio_de_referencia

__all__ = [
    "AccionDesconocida",
    "AccionDuplicada",
    "AccionNoPermitida",
    "AccionYaSellada",
    "EsperandoConfirmacion",
    "OfertaDesconocida",
    "PrecioFueraDeRango",
    "aplicar_accion",
    "cliente_meli",
    "cambia_modo_promos",
    "cerrar_acciones_por_observacion",
    "crea_aceptar",
    "crea_salir",
    "modo_actual",
]

TEXTO_HUERFANA_AL_SELLAR = (
    "la acción se envió pero ya se había dado por perdida; la siguiente lectura confirma el estado"
)

_SQL_SETTINGS = "SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1"
_SQL_OBSERVACION = """
SELECT tipo, estado, precio_min, precio_max, precio_promo
  FROM promo_observacion
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
 ORDER BY observed_at DESC, id DESC LIMIT 1
"""
_SQL_OBSERVACIONES_DE_LA_CORRIDA = """
SELECT estado, precio_promo, fin
  FROM promo_observacion
 WHERE ingest_run_id = %s AND platform = %s
   AND promo_ref = %s AND clave_oferta = %s AND externo = %s
"""

_PREFERENCIA_OBSERVACION: Mapping[str, int] = {
    "activa": 5,
    "pendiente": 4,
    "candidata": 3,
    "terminada": 2,
    "rechazada": 1,
}


def _observacion(
    conn: psycopg.Connection, plataforma: str, promo_ref: str, clave_oferta: str, externo: str
):
    return conn.execute(_SQL_OBSERVACION, (plataforma, promo_ref, clave_oferta, externo)).fetchone()


def _tipo_de_la_oferta(
    conn: psycopg.Connection, plataforma: str, promo_ref: str, clave_oferta: str, externo: str
) -> tuple[str, Decimal | None, Decimal | None, str | None]:
    fila = _observacion(conn, plataforma, promo_ref, clave_oferta, externo)
    if fila is None:
        raise OfertaDesconocida(
            f"no hay una lectura de la oferta de {externo}: no se puede saber su tipo"
        )
    tipo_codigo, estado, minimo, maximo, _precio_promo = fila
    tipo = tipo_de(plataforma, tipo_codigo)  # type: ignore[arg-type]
    if tipo.paga_por_defecto == "desconocido":
        raise OfertaDesconocida("Orbit no conoce todavía este tipo de promoción")
    return tipo.codigo, minimo, maximo, estado


def crea_aceptar(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    promo_ref: str,
    clave_oferta: str,
    externo: str,
    precio: Decimal,
    actor: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `aceptar` pendiente; exige modo live, rango y tope."""
    firma = firma_de(actor)
    if plataforma != "meli":
        raise AccionDesconocida(f"P6 solo escribe en meli; llego {plataforma!r}")
    if not isinstance(precio, Decimal) or not precio.is_finite() or precio <= 0:
        raise PrecioFueraDeRango(f"precio inválido: {precio}")
    momento = ahora_utc(ahora)
    if modo_actual(conn, plataforma) != "live":
        raise AccionNoPermitida(
            "modo apagado: Aplicar solo funciona con la escritura de promociones encendida"
        )
    tipo_codigo, minimo, maximo, estado = _tipo_de_la_oferta(
        conn, plataforma, promo_ref, clave_oferta, externo
    )
    if not tipo_de(plataforma, tipo_codigo).se_puede_aplicar:
        raise AccionNoPermitida(TEXTO_TIPO_NO_APLICABLE)
    if estado != "candidata":
        raise AccionNoPermitida(
            "la oferta ya no es una invitación abierta (estado observado: "
            f"{etiqueta(estado, 'estado_oferta_promo')})"
        )
    if minimo is None or maximo is None:
        raise PrecioFueraDeRango("la invitación no trae rango de precio para elegir")
    if not (minimo <= precio <= maximo):
        raise PrecioFueraDeRango(
            f"el precio {precio} cae fuera del rango [{minimo}, {maximo}] de la invitación"
        )
    if precio != precio.quantize(Decimal("0.01")):
        raise PrecioFueraDeRango(f"precio excede centavos: {precio}")
    referencia, moneda_ref = precio_de_referencia(conn, plataforma, externo, momento)
    try:
        valida_tope(precio, referencia, moneda_de(plataforma), moneda_ref)
    except SinReferencia:
        raise
    except ValueError as exc:
        raise PrecioFueraDeRango(str(exc)) from None
    alta = Alta(plataforma, promo_ref, clave_oferta, externo, "aceptar", "live", firma, precio)
    return registra(conn, alta, momento, sujeto="esta oferta")


def crea_salir(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    promo_ref: str,
    clave_oferta: str,
    externo: str,
    actor: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `salir` pendiente; funciona en off y en live.

    El tipo sale SIEMPRE de la observacion (nunca del cuerpo HTTP) y solo DEAL
    se puede aplicar.
    """
    firma = firma_de(actor)
    if plataforma != "meli":
        raise AccionDesconocida(f"P6 solo escribe en meli; llego {plataforma!r}")
    momento = ahora_utc(ahora)
    modo = modo_actual(conn, plataforma)
    tipo_codigo, _minimo, _maximo, _estado = _tipo_de_la_oferta(
        conn, plataforma, promo_ref, clave_oferta, externo
    )
    if not tipo_de(plataforma, tipo_codigo).se_puede_aplicar:
        raise AccionNoPermitida(TEXTO_TIPO_NO_APLICABLE)
    alta = Alta(plataforma, promo_ref, clave_oferta, externo, "salir", modo, firma)
    return registra(conn, alta, momento, sujeto="esta oferta")


def cliente_meli() -> MeliPromoWriteClient:
    """El cliente de escritura con la llave del bridge; sin ella, `ReputacionError`."""
    from app.meli.client import MeliCredentials

    return MeliPromoWriteClient(creds=MeliCredentials.from_secrets_dir())


def _envia_meli(conn: psycopg.Connection, fila: Accion, cliente: Any | None) -> AcusePromo:
    tipo_codigo, _minimo, _maximo, _estado_obs = _tipo_de_la_oferta(
        conn, fila.plataforma, fila.promo_ref, fila.clave_oferta, fila.externo
    )
    if not tipo_de(fila.plataforma, tipo_codigo).se_puede_aplicar:  # type: ignore[arg-type]
        raise AccionNoPermitida(TEXTO_TIPO_NO_APLICABLE)
    puerta = cliente if cliente is not None else cliente_meli()
    if fila.accion == "aceptar":
        if fila.precio_pedido is None:
            raise PrecioFueraDeRango("aceptar sin precio pedido")
        return puerta.aceptar(
            fila.externo, fila.promo_ref, tipo_codigo, fila.precio_pedido, fila.modo
        )
    if fila.accion == "salir":
        return puerta.salir(fila.externo, fila.promo_ref, tipo_codigo, fila.modo)
    raise AccionDesconocida(  # pragma: no cover - el CHECK de la tabla ya lo impide
        f"accion invalida: {fila.accion!r}"
    )


def aplicar_accion(
    conn: psycopg.Connection,
    accion_id: int,
    *,
    cliente: Any | None = None,
    ahora: dt.datetime | None = None,
) -> dict:
    """Escritura por la puerta sellada + sello del acuse (protocolo P6/P7).

    La fila ya debe estar `pendiente` y confirmada (el INSERT + COMMIT lo hizo
    `crea_*`). Un fallo aquí deja la fila pendiente: la lectura la cierra como
    huerfana a los 5 minutos.
    """
    momento = ahora_utc(ahora)
    fila = lee_accion(conn, accion_id)
    if fila is None:
        raise AccionDesconocida(f"la acción {accion_id} no existe")
    if fila.estado != "pendiente":
        raise AccionYaSellada(
            f"la acción {accion_id} ya está cerrada "
            f"({etiqueta(fila.estado, 'estado_accion_promo')}): no se repite"
        )
    acuse: AcusePromo | AcuseAmazon
    if fila.plataforma == "meli":
        acuse = _envia_meli(conn, fila, cliente)
    elif fila.plataforma in PLATAFORMAS_AMAZON:
        acuse = envia_amazon(fila, moneda_de(fila.plataforma), cliente)  # type: ignore[arg-type]
    else:  # pragma: no cover - el vocabulario de `platform` ya lo impide
        raise AccionDesconocida(f"plataforma sin escritura: {fila.plataforma!r}")
    if not sella(conn, accion_id, fila.accion, acuse, momento):
        return {
            "accion_id": int(accion_id),
            "accion": fila.accion,
            "estado": "terminada_sin_observar",
            "codigo": acuse.codigo,
            "motivo": TEXTO_HUERFANA_AL_SELLAR,
        }
    motivo = acuse.motivo
    if (
        fila.accion == "salir"
        and acuse.estado == "rechazada"
        and acuse.estado_http is not None
        and 400 <= acuse.estado_http < 500
    ):
        # Un reintento de Salir cuyo primer DELETE si llego puede volver 4xx:
        # la lectura siguiente confirma si ya se salio.
        aviso = "puede que ya hayas salido; la lectura siguiente lo confirma"
        motivo = f"{motivo}. {aviso}" if motivo else aviso
    return {
        "accion_id": int(accion_id),
        "accion": fila.accion,
        "estado": acuse.estado,
        "codigo": acuse.codigo,
        "motivo": motivo,
    }


def cambia_modo_promos(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    modo: str,
    actor: str,
    ahora: dt.datetime | None = None,
) -> dict:
    """Unico escritor de `promos_escritura.<plataforma>` (via guarda_config)."""
    if plataforma not in PLATAFORMAS_PROMOS_ESCRITURA:
        raise AccionDesconocida(f"plataforma fuera del universo: {plataforma!r}")
    if modo not in ("off", "live"):
        raise ValueError(f"modo debe ser off o live, llego {modo!r}")
    firma = (actor or "").strip()
    if not firma:
        raise ValueError("el cambio de modo exige un actor no vacio")
    momento = ahora_utc(ahora)
    with tx_durable(conn):
        lock_config_version(conn)
        fila = conn.execute(_SQL_SETTINGS).fetchone()
        if fila is None:
            raise ValueError("no hay config_version vigente: no se puede fijar el modo")
        base, settings = int(fila[0]), fila[1]
        crudo = settings if isinstance(settings, Mapping) else {}
        actual = modo_promos_escritura(crudo, plataforma)
        if actual == modo:
            return {
                "plataforma": plataforma,
                "modo": modo,
                "cambio": False,
                "config_version_id": base,
            }
        guardado = guarda_config(
            conn,
            platform=plataforma,
            base_config_version_id=base,
            ahora=momento,
            actor=firma,
            confirma=False,
            promos_escritura={plataforma: modo},
        )
    return {
        "plataforma": plataforma,
        "modo": modo,
        "cambio": True,
        "config_version_id": guardado["config_version_id"],
        "label": guardado["label"],
    }


def _veredicto(
    accion: str, estado: str, precio_promo: Any, precio_pedido: Decimal | None
) -> Veredicto:
    """Estado de cierre de la ultima accion efectiva."""
    if accion == "aceptar":
        if estado in ("pendiente", "activa"):
            if precio_pedido is not None and precio_promo is not None:
                observado = Decimal(str(precio_promo))
                if observado != precio_pedido:
                    return "observada_no_activa"
            return "observada_activa"
        return "observada_no_activa"
    # salir: candidata/terminada/rechazada = ya no corre (salida lograda)
    if estado in ("pendiente", "activa"):
        return "observada_activa"
    return "observada_no_activa"


def _observacion_viva(filas: Sequence[tuple]) -> tuple[str, Any, Any]:
    """La observacion mas viva (activa > pendiente > candidata > terminada)."""
    return max(filas, key=lambda fila: _PREFERENCIA_OBSERVACION.get(fila[0], 0))


def _juez_meli(
    conn: psycopg.Connection, corrida: Corrida, ultima: Accion, _sellada: dt.datetime
) -> Veredicto | None:
    """Juzga con las filas de la oferta en la corrida; sin filas no se toca.

    "No vista" no es "no activa": una publicacion saltada no cierra nada.
    `pending` de MeLi cuenta como `observada_activa`; un relampago cuyo `fin`
    ya paso antes de la lectura cierra `terminada_sin_observar`.
    """
    observaciones = conn.execute(
        _SQL_OBSERVACIONES_DE_LA_CORRIDA,
        (corrida.id, corrida.plataforma, ultima.promo_ref, ultima.clave_oferta, ultima.externo),
    ).fetchall()
    if not observaciones:
        return None
    if any(
        isinstance(fila[2], dt.datetime) and fila[2] <= corrida.started_at for fila in observaciones
    ):
        return "terminada_sin_observar"
    elegida = _observacion_viva(observaciones)
    return _veredicto(ultima.accion, str(elegida[0]), elegida[1], ultima.precio_pedido)


def cerrar_acciones_por_observacion(
    conn: psycopg.Connection,
    run_id: int,
    *,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra acciones de MeLi con la foto de una corrida `promos_meli`."""
    return cierra_por_corrida(
        conn,
        run_id,
        fuentes=("promos_meli",),
        fuente_ajena="no es una corrida de promociones",
        juez=_juez_meli,
        ahora=ahora,
    )
