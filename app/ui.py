"""UI server-rendered del dashboard (ORBIT 16 - DASHBOARD 01, task 1.6).

Cuatro pantallas Jinja2 (brief §2): Resumen (contrato multicanal de
publicidad), Campanas (tabla 30d con target efectivo y procedencia),
Decisiones (feed por cursor) y Salud (snapshot + historico 14d + skips).

Sellos (plan 1.6 + brief §6):

- Server-rendered con Jinja2 PINNEADA (pyproject + uv.lock commiteado).
- AUTOESCAPE VERIFICADO (no asumido): el search_term (texto libre del
  comprador, el vector XSS real) va por {{ }} y el entorno de Jinja2Templates
  escapa; el test demuestra el caso sin autoescape (regla 9).
- Los datos hacia JS pasan EXCLUSIVAMENTE por |tojson (decision 12) en un
  bloque <script type="application/json">; el cliente los parsea con
  JSON.parse y el dinero string con Number() (decision 7: el backend jamas
  emite floats de dinero).
- Lib de graficas VENDOREADA (Chart.js 4.4.9 en /static/vendor, brief §6):
  cero CDN y cero hosts externos en el HTML.
- Headers CSP default-src 'self' y Cache-Control: no-store en el HTML: los
  agrega el middleware de app/main.py (consistente para toda la superficie
  HTML).
- Un camino (regla 2): esta capa CONSUME los endpoints de app/api_dashboard
  (la misma conexion de lectura ConexionLectura), jamas reimplementa queries.

DETERMINISMO: las paginas delegan en los endpoints, que leen el reloj del Resumen (hoy_resumen).
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from typing import Annotated, get_args
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from jinja2.utils import htmlsafe_json_dumps

from app import api_dashboard as dash
from app import api_envios, familias, formato
from app import api_reputacion as reput
from app.api import ConexionLectura
from app.dashboard_resumen import CANALES as CANALES_RESUMEN
from app.dashboard_resumen import CANALES_POR_DEFECTO, PERIODOS
from app.envios import lectura as envios_lectura
from app.envios.estado import Estado, Tipo
from app.envios.modelo import Plataforma
from app.etiquetas import etiqueta, registro_navegador
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.goals import PELDANOS_CASCADA
from app.precio import cobertura as cobertura_precio
from app.precio import fuentes as fuentes_precio
from app.promos import lectura as promos_lectura
from app.promos.modelo import TEXTO_TIPO_NO_APLICABLE, TOPE_DESCUENTO
from app.promos.modo_config import modo_promos_escritura
from app.redaction import scrub
from app.ui_campanas import (  # noqa: F401 - reexport para pruebas y tabla
    COLUMNAS_NUMERICAS,
    COLUMNAS_ORDEN,
    ESTADOS_CAMPANA,
    VISTAS_RAPIDAS,
    _decimal_o_none,
    _pasa_filtro,
    _texto_filtro,
    _valor_orden,
    filtra_y_ordena_campanas,
    presenta_campanas,
    vista_tabla_campanas,
)
from app.ui_contribucion import vista_contribucion
from app.ui_decisiones import TIPOS_TAB, vista_decisiones
from app.ui_metricas import kpis_inertes, vista_resumen
from app.ui_salud import vista_salud

logger = logging.getLogger(__name__)

router = APIRouter(prefix="", tags=["dashboard-ui"])

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
# Jinja2Templates de Starlette crea el Environment con autoescape=True:
# el search_term del comprador nunca se inyecta crudo en el HTML (los tests
# de 1.6 lo VERIFICAN, no lo asumen — regla 9).
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


def version_estaticos(raiz: Path) -> str:
    """Huella de CSS/JS al arrancar: un deploy nuevo no hereda la cache vieja."""
    huella = sha256()
    for archivo in sorted(raiz.rglob("*")):
        if archivo.is_file() and archivo.suffix in (".css", ".js"):
            huella.update(archivo.relative_to(raiz).as_posix().encode())
            huella.update(b"\0")
            huella.update(sha256(archivo.read_bytes()).digest())
    return huella.hexdigest()[:16]


templates.env.globals["asset_version"] = version_estaticos(_TEMPLATES_DIR.parent / "static")


def dinero_miles_ui(valor: str | None) -> str | None:
    """Presentacion con signo de pesos/dolares, separador de miles y 2 decimales."""
    if valor is None:
        return None
    try:
        return f"${Decimal(valor):,.2f}"
    except (InvalidOperation, ValueError):
        return valor


def porcentaje_ui(valor: str | None) -> str | None:
    """Tanto por uno a porcentaje («0.2150» -> «21.50 %»). None queda None;
    si no parsea, se deja igual."""
    if valor is None:
        return None
    try:
        return f"{Decimal(valor) * 100:.2f} %"
    except (InvalidOperation, ValueError):
        return valor


templates.env.filters.update(formato.FILTROS)
templates.env.filters["etiqueta"] = etiqueta
# El registro viaja una vez por pagina (base.html) para Orbit.etiqueta; se
# serializa al arrancar porque no cambia en vida del proceso.
templates.env.globals["registro_etiquetas"] = htmlsafe_json_dumps(registro_navegador())
templates.env.filters["dinero_miles_ui"] = dinero_miles_ui
templates.env.filters["porcentaje_ui"] = porcentaje_ui
templates.env.filters["kpis_inertes"] = kpis_inertes
templates.env.filters["vista_resumen"] = vista_resumen
templates.env.filters["vista_decisiones"] = vista_decisiones


def pagina_error(request: Request, status_code: int) -> HTMLResponse:
    """Pagina de error en espanol, sin consultar la base para dibujar el menu."""
    respuesta = templates.TemplateResponse(
        request,
        "error.html",
        {"pantalla": "error"},
        status_code=status_code,
    )
    respuesta.headers["Content-Security-Policy"] = "default-src 'self'"
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


def _parse_fecha(valor):
    """ISO (fecha u hora, con o sin zona) o date/datetime a datetime UTC ingenuo."""
    if valor is None:
        return None
    if isinstance(valor, dt.datetime):
        momento = valor
    elif isinstance(valor, dt.date):
        momento = dt.datetime(valor.year, valor.month, valor.day)
    else:
        try:
            momento = dt.datetime.fromisoformat(str(valor))
        except ValueError:
            return None
    if momento.tzinfo is not None:
        momento = momento.astimezone(dt.UTC).replace(tzinfo=None)
    return momento


def fecha_corta(valor) -> str:
    """6 sep. Un instante cuenta en su dia del centro de Mexico. None o
    inparseable = dato visible, no excepcion. Las horas van por `fecha_hora`."""
    return formato.fecha_corta(valor)


def hace(valor, ahora=None) -> str:
    """Antiguedad corta: ahorita / hace N min / hace N h / ayer / hace N d."""
    momento = _parse_fecha(valor)
    if momento is None:
        return "—"
    ref = _parse_fecha(ahora)
    if ref is None:
        ref = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    segundos = (ref - momento).total_seconds()
    if segundos < 0:
        return "—"
    if segundos < 60:
        return "ahorita"
    if segundos < 3600:
        return f"hace {int(segundos // 60)} min"
    if segundos < 86400:
        return f"hace {int(segundos // 3600)} h"
    dias = int(segundos // 86400)
    if dias == 1:
        return "ayer"
    return f"hace {dias} d"


templates.env.filters["fecha_corta"] = fecha_corta
templates.env.filters["hace"] = hace


def _limpia_query(valor: str | None) -> str | None:
    """Query vacia o solo espacios = ausente (el form GET manda "")."""
    if valor is None:
        return None
    limpio = valor.strip()
    return limpio or None


def _fecha_query(valor: str | None, nombre: str) -> dt.date | None:
    """Fecha YYYY-MM-DD o ausente. El form GET manda ""; un texto raro es 422."""
    limpio = _limpia_query(valor)
    if limpio is None:
        return None
    try:
        return dt.date.fromisoformat(limpio)
    except ValueError:
        raise HTTPException(
            status_code=422, detail=f"{nombre} no es una fecha YYYY-MM-DD"
        ) from None


def _periodo_query(valor: str | None, rango: bool) -> int | None:
    """7, 30 o 90. Con desde y hasta el contrato ignora el preset."""
    limpio = _limpia_query(valor)
    if limpio is None:
        return None
    if limpio in {str(item) for item in PERIODOS}:
        return int(limpio)
    if rango:
        return None
    raise HTTPException(status_code=422, detail="periodo fuera de vocabulario")


def _vocab_o_422(valor: str | None, permitidos: frozenset[str], nombre: str) -> str | None:
    """Vocabulario cerrado: valor ajeno -> 422 (mismo patron que el feed)."""
    limpio = _limpia_query(valor)
    if limpio is None:
        return None
    if limpio not in permitidos:
        raise HTTPException(status_code=422, detail=f"{nombre} fuera de vocabulario")
    return limpio


def _pagina_mercado(
    request: Request,
    conn: ConexionLectura,
    plataforma: str | None,
    *,
    lector,
    template: str,
    pantalla: str,
) -> HTMLResponse:
    """Helper comun para pantallas filtradas por `?plataforma=` (default amazon_mx)."""
    mercado = _vocab_o_422(plataforma, frozenset(PLATAFORMAS_MONEDA), "plataforma")
    datos = lector(conn=conn, plataforma=mercado or "amazon_mx")
    return templates.TemplateResponse(request, template, {"pantalla": pantalla, **datos})


@router.get("/", response_class=HTMLResponse)
def resumen(
    request: Request,
    conn: ConexionLectura,
    canal: Annotated[str | None, Query()] = None,
    periodo: Annotated[str | None, Query()] = None,
    desde: Annotated[str | None, Query()] = None,
    hasta: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Resumen multicanal. Presenta `resumen_ads` tal cual: no suma ni promedia."""
    canal_id = _vocab_o_422(canal, frozenset(CANALES_RESUMEN), "canal")
    desde_d = _fecha_query(desde, "desde")
    hasta_d = _fecha_query(hasta, "hasta")
    periodo_n = _periodo_query(periodo, desde_d is not None and hasta_d is not None)
    contrato = dash.resumen_ads(
        conn,
        periodo=periodo_n if periodo_n is not None else dash.DIAS_PERIODO_DEFAULT,
        desde=desde_d,
        hasta=hasta_d,
        canal=canal_id,
    )
    return templates.TemplateResponse(
        request,
        "resumen.html",
        {
            "pantalla": "resumen",
            "contrato": contrato,
            "filtro": {
                "canal": canal_id or "",
                "periodo": periodo_n if periodo_n is not None else dash.DIAS_PERIODO_DEFAULT,
                "desde": desde_d.isoformat() if desde_d else "",
                "hasta": hasta_d.isoformat() if hasta_d else "",
                "canales": CANALES_POR_DEFECTO,
            },
        },
    )


@router.get("/campanas", response_class=HTMLResponse)
def pagina_campanas(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
    estado: Annotated[str | None, Query()] = None,
    ordenar: Annotated[str | None, Query()] = None,
    direccion: Annotated[str | None, Query(alias="dir")] = None,
    nombre: Annotated[str | None, Query()] = None,
    clicks: Annotated[str | None, Query()] = None,
    acos: Annotated[str | None, Query()] = None,
    cost: Annotated[str | None, Query()] = None,
    revenue: Annotated[str | None, Query()] = None,
    target: Annotated[str | None, Query()] = None,
    procedencia: Annotated[str | None, Query()] = None,
    vista: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Campanas: lista 30d agrupada por estado frente a la meta, con la meta
    efectiva y su procedencia, y tarjetas por canal (Amazon MX, Amazon US y
    Mercado Libre). Cada fila lleva su moneda (regla 4). Filtros, orden y
    vista son query params del GET: la CSP prohibe JS inline."""
    plataforma = _vocab_o_422(plataforma, frozenset(CANALES_RESUMEN), "plataforma")
    estado = _vocab_o_422(estado, frozenset(ESTADOS_CAMPANA), "estado")
    ordenar = _vocab_o_422(ordenar, frozenset(COLUMNAS_ORDEN), "ordenar")
    direccion = _vocab_o_422(direccion, frozenset({"asc", "desc"}), "dir")
    procedencia = _vocab_o_422(procedencia, frozenset(PELDANOS_CASCADA) | {"mixto"}, "procedencia")
    vista_id = _vocab_o_422(vista, VISTAS_RAPIDAS, "vista") or "todas"
    filtros = {
        "plataforma": plataforma,
        "estado": estado,
        "nombre": _limpia_query(nombre),
        "clicks": _limpia_query(clicks),
        "acos": _limpia_query(acos),
        "cost": _limpia_query(cost),
        "revenue": _limpia_query(revenue),
        "target": _limpia_query(target),
        "procedencia": procedencia,
    }
    datos = dash.campanas(conn=conn, platform=plataforma)
    items = filtra_y_ordena_campanas(datos["items"], filtros, ordenar, direccion)

    # Tarjetas y conteos: lista del formulario. Los grupos obedecen la vista.
    presentacion = presenta_campanas(items, vista_id)
    return templates.TemplateResponse(
        request,
        "campanas.html",
        {
            "pantalla": "campanas",
            "presentacion": presentacion,
            "vista": vista_tabla_campanas(
                filtros, ordenar, direccion, None if vista_id == "todas" else vista_id
            ),
        },
    )


@router.get("/campanas/nuevas", response_class=HTMLResponse)
def pagina_fabrica(request: Request) -> HTMLResponse:
    """Formulario de fabrica; catalogo y operaciones usan su API unica."""
    return templates.TemplateResponse(request, "fabrica.html", {"pantalla": "fabrica"})


def _href_decisiones(page: int | None, tipo: str, q: str | None) -> str:
    """Enlace relativo que CONSERVA tipo y busqueda al paginar."""
    params: list[tuple[str, str]] = []
    if page is not None:
        params.append(("page", str(page)))
    if tipo != "todas":
        params.append(("tipo", tipo))
    if q:
        params.append(("q", q))
    return "?" + urlencode(params) if params else "/decisiones"


@router.get("/decisiones", response_class=HTMLResponse)
def pagina_decisiones(
    request: Request,
    conn: ConexionLectura,
    page: Annotated[int, Query(ge=1)] = 1,
    tipo: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Decisiones: pagina numerada con filtro por tipo y busqueda en TODAS las
    decisiones (decision del dueno 1). `?page=` es un GET sin JS; el
    search_term se renderiza ESCAPADO."""
    tipo_id = tipo if tipo in dash.TIPOS_DECISION else "todas"
    busqueda = (q or "").strip()[:200] or None
    items, ventana = dash.decisiones_pagina(
        conn=conn,
        page=page,
        page_size=dash.LIMITE_FEED_DEFAULT,
        tipo=tipo_id,
        q=busqueda,
    )
    conteos = dash.decisiones_conteos(conn=conn, q=busqueda)
    tabs = [
        {
            "id": clave,
            "label": etiqueta,
            "n": conteos.get(clave, 0),
            "activo": clave == tipo_id,
            "href": _href_decisiones(None, clave, busqueda),
        }
        for clave, etiqueta in TIPOS_TAB
    ]
    return templates.TemplateResponse(
        request,
        "decisiones.html",
        {
            "pantalla": "decisiones",
            "items": items,
            "ventana": ventana,
            "tabs": tabs,
            "filtro": {"tipo": tipo_id, "q": busqueda or ""},
            "href_prev": _href_decisiones(ventana.prev, tipo_id, busqueda)
            if ventana.prev
            else None,
            "href_next": _href_decisiones(ventana.next, tipo_id, busqueda)
            if ventana.next
            else None,
            "href_limpiar": _href_decisiones(None, tipo_id, None),
        },
    )


@router.get("/salud", response_class=HTMLResponse)
def pagina_salud(
    request: Request, conn: ConexionLectura, plataforma: str | None = None
) -> HTMLResponse:
    """Salud: snapshot por plataforma + historico 14d + skips, en pestanas."""
    datos = dash.salud(conn=conn)
    vista = vista_salud(datos.get("plataformas"), datos.get("jev"), plataforma)
    return templates.TemplateResponse(request, "salud.html", {"pantalla": "salud", "vista": vista})


@router.get("/precios", response_class=HTMLResponse)
def pagina_precios(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Precios (REPRICING 01 A.6, S7): cinco bloques por plataforma en orden
    (cobertura, con goal, hecho/habria-hecho, no evaluados, divergente).
    Un camino (regla 2): los datos salen de `dash.precios` (el mismo
    endpoint JSON); el contraste del puente reusa
    `fuentes.contar_listing_identidad` + `cobertura.aviso_puente` del motor,
    sin SQL nuevo en esta capa. Sin esquema 0039 el endpoint levanta 503 y
    la pantalla lo muestra como error visible (nunca 500)."""
    try:
        datos = dash.precios(conn=conn)
    except HTTPException as exc:
        return templates.TemplateResponse(
            request,
            "precios.html",
            {"pantalla": "precios", "error": exc.detail},
            status_code=exc.status_code,
        )
    plataformas = {}
    for plataforma, bloque in datos["plataformas"].items():
        try:
            puente = fuentes_precio.contar_listing_identidad(conn, platform=plataforma)
        except Exception as exc:
            logger.warning("precios: puente %s ilegible: %s", plataforma, scrub(str(exc)))
            puente = None
        recuadro = bloque["recuadro"]
        plataformas[plataforma] = {
            **bloque,
            "puente": puente,
            "aviso_puente": (
                cobertura_precio.aviso_puente(activas=recuadro["activas"], puente=puente)
                if puente is not None
                else None
            ),
        }
    return templates.TemplateResponse(
        request,
        "precios.html",
        {
            "pantalla": "precios",
            "hoy": datos["hoy"],
            "plataformas": plataformas,
            "resultados_evaluados": cobertura_precio.RESULTADOS_EVALUADOS,
        },
    )


@router.get("/contribucion", response_class=HTMLResponse)
def pagina_contribucion(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Contribucion antes de comisiones por campana (ORBIT 06 1.4): rollup de
    hijas, rango solo anunciado .. todo lo comprado, ventana D-15/90d,
    fx_source si aplica. Sin JS."""
    datos = dash.contribucion_campanas(conn=conn)
    return templates.TemplateResponse(
        request,
        "contribucion.html",
        {"pantalla": "contribucion", "vista": vista_contribucion(datos["plataformas"])},
    )


@router.get("/inertes", response_class=HTMLResponse)
def pagina_inertes(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Inertes: hojas sin trafico con su clasificacion (BIDS 01 1.3), su
    puerta de antiguedad (en espera / archivable desde) y el resumen de
    lotes de archivado (BIDS 01 2.6). Server-rendered desde el endpoint
    (regla 22); el texto de la hoja se renderiza ESCAPADO ({{ }}) —
    keyword_text es el vector XSS real."""
    datos = dash.inertes(conn=conn)
    return templates.TemplateResponse(
        request,
        "inertes.html",
        {
            "pantalla": "inertes",
            "totales": datos["totales"],
            "items": datos["items"],
            "lotes": datos["lotes"],
        },
    )


@router.get("/cortes", response_class=HTMLResponse)
@router.get("/propuestas", response_class=HTMLResponse)
def pagina_cortes(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Propuestas pendientes de decision (ORBIT 04 3.1, sellado 20; CORTES UI
    01 D1: la pantalla se llama Propuestas, la ruta /cortes sigue viva y
    /propuestas es alias de la misma vista). Tabla de pending_veto/released
    con su vencimiento y boton Rechazar (mini-form inline con
    dias/actor/token). El submit lo cablea /static/js/cortes.js contra el
    endpoint autenticado de app/api_write.py (la CSP prohibe JS inline). El
    search_term se renderiza ESCAPADO ({{ }}) — es el vector XSS real."""
    datos = dash.cortes(conn=conn)
    return templates.TemplateResponse(
        request,
        "cortes.html",
        {
            "pantalla": "cortes",
            "items": datos["items"],
            # C.4 B2: propuestas de campana en la misma pantalla.
            "propuestas_campana": datos.get("propuestas_campana", []),
            # S.5 J5b: la senal viaja con .get (el contrato viejo no la trae).
            "senal_disponible": datos.get("senal_disponible", True),
            "bloqueos_jev": datos["bloqueos_jev"],
            "bloqueos_disponibles": datos["bloqueos_disponibles"],
            # MELI ADS 01 (M5): bloque de Mercado Libre (visible solo en live).
            "meli_ads": datos.get("meli_ads"),
        },
    )


@router.get("/gasto-sin-venta", response_class=HTMLResponse)
def pagina_gasto_sin_venta(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Gasto sin venta (JEV ADS 02, S.5 J5b): busquedas que gastan y no venden."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.gasto_sin_venta,
        template="gasto_sin_venta.html",
        pantalla="gasto-sin-venta",
    )


@router.get("/keywords-danadas", response_class=HTMLResponse)
def pagina_keywords_danadas(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Keywords danadas (BIDS 02, P.3b): vendian y perdieron trafico tras un recorte."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.keywords_danadas,
        template="keywords_danadas.html",
        pantalla="keywords-danadas",
    )


@router.get("/ruido", response_class=HTMLResponse)
def pagina_ruido(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Tablero de ruido (BIDS 02, P.5): decisiones y abstenciones por ciclo."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.ruido,
        template="ruido.html",
        pantalla="ruido",
    )


@router.get("/donde-poner-el-dinero", response_class=HTMLResponse)
def pagina_donde_poner_el_dinero(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Donde poner el dinero (BIDS 02, P.1): gasto y ACoS por tipo de campana."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.donde_poner_el_dinero,
        template="donde_poner_el_dinero.html",
        pantalla="donde-poner-el-dinero",
    )


@router.get("/productos-sin-clics", response_class=HTMLResponse)
def pagina_productos_sin_clics(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Productos sin clics (BIDS 02, P.4): candidatos a impulsar e impulsos en curso."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.productos_sin_clics,
        template="productos_sin_clics.html",
        pantalla="productos-sin-clics",
    )


@router.get("/busquedas-sin-venta", response_class=HTMLResponse)
def pagina_busquedas_sin_venta(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Busquedas que gastan sin vender (BIDS 02, P.6): solo lectura."""
    return _pagina_mercado(
        request,
        conn,
        plataforma,
        lector=dash.busquedas_sin_venta,
        template="busquedas_sin_venta.html",
        pantalla="busquedas-sin-venta",
    )


@router.get("/settings", response_class=HTMLResponse)
def pagina_settings(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Settings de escritura (DASHBOARD 01 3.1, E1-E6): target vigente con
    procedencia, caps, fraccion del margen y goals (sin harvest ni mode).
    La escritura la dispara /static/js/settings.js con x-orbit-token.

    Bloque 9: esta vista queda enfocada en Plataformas; Temporadas y Goals
    viven en sus propias rutas y reutilizan el MISMO lector `settings`."""
    datos = dash.settings(conn=conn)
    return templates.TemplateResponse(
        request, "settings.html", {"pantalla": "settings", "datos": datos}
    )


@router.get("/settings/temporadas", response_class=HTMLResponse)
def pagina_temporadas(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Temporadas de venta (bloque 9): calendario y reglas globales, y una
    plataforma por vista con el mismo contrato de escritura de settings.js.
    Solo lectura aqui: el POST lo dispara /static/js/settings.js."""
    datos = dash.settings(conn=conn)
    return templates.TemplateResponse(
        request,
        "temporadas.html",
        {"pantalla": "temporadas", "datos": datos, "hoy": dt.datetime.now(dt.UTC)},
    )


@router.get("/settings/goals", response_class=HTMLResponse)
def pagina_goals(request: Request, conn: ConexionLectura) -> HTMLResponse:
    """Goals de campana (bloque 9): metas por campana con su precedencia,
    una plataforma por vista y el mismo `form[data-settings-goal]` de
    settings.js. Solo lectura aqui: la escritura va por la API existente."""
    datos = dash.settings(conn=conn)
    return templates.TemplateResponse(request, "goals.html", {"pantalla": "goals", "datos": datos})


PLATAFORMAS_REPUTACION = frozenset({"meli", "amazon_mx", "amazon_us"})
TENDENCIAS_REPUTACION = frozenset({"sube", "baja", "estable", "sin-dato"})
PLATAFORMAS_PROMOS = frozenset({"meli", "amazon_mx", "amazon_us"})
PROMOS_OFERTAS_DETALLE = {
    "meli": "Invitaciones y descuentos de Mercado Libre",
    "amazon_mx": "Cupones, ofertas y precios rebajados de Amazon MX",
    "amazon_us": "Cupones, ofertas y precios rebajados de Amazon US",
}


def filtra_listings_reputacion(
    listings: list[dict], q: str | None, plataforma: str | None, tendencia: str | None
) -> list[dict]:
    """Vista de la tabla: AND de los filtros presentes, en memoria."""
    visibles = listings
    if plataforma:
        visibles = [li for li in visibles if li.get("platform") == plataforma]
    if tendencia:
        visibles = [li for li in visibles if li.get("tendencia") == tendencia]
    if q:
        pedido = q.casefold()
        visibles = [li for li in visibles if pedido in (li.get("external_id") or "").casefold()]
    return visibles


@router.get("/reputacion", response_class=HTMLResponse)
def pagina_reputacion(
    request: Request,
    conn: ConexionLectura,
    q: Annotated[str | None, Query()] = None,
    plataforma: Annotated[str | None, Query()] = None,
    tendencia: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Reputacion v1 (REPUTACION 01 A.6, acta 0.5 §6 + rediseno handoff
    Orbit UI 2026-09-08): KPIs, alertas abiertas primero, listings con
    estrellas y chips, reviews y preguntas en dos columnas, cuenta MeLi.
    Server-rendered sin JS: el texto externo va por {{ }} (autoescape
    Jinja); imagenes fuera de v1; enlaces solo allowlist Amazon dp (los
    arma la API). Filtros GET de la tabla (q/plataforma/tendencia) con
    vocabulario cerrado en los selects."""
    filtros = {
        "q": _limpia_query(q),
        "plataforma": _vocab_o_422(plataforma, PLATAFORMAS_REPUTACION, "plataforma"),
        "tendencia": _vocab_o_422(tendencia, TENDENCIAS_REPUTACION, "tendencia"),
    }
    resumen = reput.carga_resumen(conn=conn)
    resumen["listings"] = filtra_listings_reputacion(
        resumen["listings"], filtros["q"], filtros["plataforma"], filtros["tendencia"]
    )
    return templates.TemplateResponse(
        request,
        "reputacion.html",
        {
            "pantalla": "reputacion",
            "resumen": resumen,
            "filtros": filtros,
            "ahora": dt.datetime.now(dt.UTC),
        },
    )


_VOCABULARIOS_ENVIOS = {
    "vista": get_args(envios_lectura.Vista),
    "plataforma": get_args(Plataforma),
    "tipo": get_args(Tipo),
    "estado": get_args(Estado),
}


def _href_envios(filtros: envios_lectura.Filtros, page: int = 1) -> str:
    """Enlace relativo que conserva vista, filtros y pagina."""
    params = {clave: valor for clave, valor in asdict(filtros).items() if valor is not None}
    if page > 1:
        params["page"] = page
    return "/envios?" + urlencode(params)


@router.get("/envios", response_class=HTMLResponse)
def pagina_envios(
    request: Request,
    conn: ConexionLectura,
    vista: Annotated[str | None, Query()] = None,
    plataforma: Annotated[str | None, Query()] = None,
    tipo: Annotated[str | None, Query()] = None,
    estado: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> HTMLResponse:
    """Envios (ENVIOS 01 §4): lecturas, vistas, filtros y paquetes. Solo
    consulta, sin JS propio; los datos son los de `GET /api/envios`."""
    recibidos = {"vista": vista, "plataforma": plataforma, "tipo": tipo, "estado": estado}
    pedidos = {
        nombre: _vocab_o_422(valor, frozenset(_VOCABULARIOS_ENVIOS[nombre]), nombre)
        for nombre, valor in recibidos.items()
    } | {"q": _limpia_query(q)}
    filtros = envios_lectura.Filtros(**{k: v for k, v in pedidos.items() if v is not None})
    datos = api_envios.carga_envios(conn, filtros, page)
    return templates.TemplateResponse(
        request,
        "envios.html",
        {
            "pantalla": "envios",
            "datos": datos,
            "filtros": filtros,
            "vocabularios": _VOCABULARIOS_ENVIOS,
            "vistas": [
                {"id": v, "href": _href_envios(replace(filtros, vista=v))}
                for v in _VOCABULARIOS_ENVIOS["vista"]
            ],
            "href_limpiar": _href_envios(envios_lectura.Filtros(vista=filtros.vista)),
            "href_buscar_en_todos": _href_envios(replace(filtros, vista="todos"))
            if filtros.q and filtros.vista != "todos"
            else None,
            "href_anterior": _href_envios(filtros, page - 1) if page > 1 else None,
            "href_siguiente": _href_envios(filtros, page + 1) if page < datos["paginas"] else None,
        },
    )


@router.get("/promociones", response_class=HTMLResponse)
def pagina_promociones(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Promociones (PROMOCIONES 01 P5, seccion 9): invitaciones abiertas de
    cada plataforma con su veredicto, lo que corre ahora y un simulador que
    recalcula sin guardar nada. Solo lectura: los botones de aplicar y salir
    llegan en P6/P7."""
    elegida = _vocab_o_422(plataforma, PLATAFORMAS_PROMOS, "plataforma") or "meli"
    datos = promos_lectura.carga_promociones(
        conn,
        elegida,
        ahora=dt.datetime.now(dt.UTC),  # type: ignore[arg-type]
    )
    # PROMOCIONES 01 P6/P7: los botones se abren en `live`; la ausencia de
    # `promos_escritura.<plataforma>` es `off` (fail-closed). La lectura la hace
    # app_read sobre config_version; el unico escritor es `python -m app.promos
    # modo`.
    fila_config = conn.execute(
        "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
    ).fetchone()
    modo_escritura = modo_promos_escritura(
        fila_config[0] if fila_config is not None else None, elegida
    )
    selector_plataformas = [
        {
            "id": canal,
            "nombre": etiqueta(canal, "plataforma"),
            "detalle": PROMOS_OFERTAS_DETALLE[canal],
            "href": f"/promociones?plataforma={canal}",
        }
        for canal in ("meli", "amazon_mx", "amazon_us")
    ]
    return templates.TemplateResponse(
        request,
        "promociones.html",
        {
            "pantalla": "promociones",
            "datos": datos,
            "plataforma": elegida,
            "selector_plataformas": selector_plataformas,
            "selector_actual": elegida,
            "selector_titulo": "Plataformas",
            "selector_id": "promociones",
            "simulador": {
                "plataforma": elegida,
                "endpoint": "/api/promos/simulador",
                "cargo_permitido": elegida != "meli",
                "limite": promos_lectura.LIMITE_SIMULADOR,
            },
            "escritura": {
                "modo": modo_escritura,
                "endpoint": "/api/promos",
                "tope_pct": format((TOPE_DESCUENTO * 100).normalize(), "f"),
                "texto_no_aplicable": TEXTO_TIPO_NO_APLICABLE,
            },
        },
    )


@router.get("/familias", response_class=HTMLResponse)
def pagina_familias(
    request: Request,
    conn: ConexionLectura,
    plataforma: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    sin_familia: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Familias en dos niveles (A2): arbol con conteo, ventas 90d y origen
    de meta; productos con etiqueta o insignia "sin familia"; buscador,
    filtro sin-familia y asignacion masiva. Lee por app/familias.py (un
    camino); escribe por /api/familias* con x-orbit-token desde
    /static/js/familias.js."""
    filtros = {
        "plataforma": _vocab_o_422(plataforma, frozenset(PLATAFORMAS_MONEDA), "plataforma")
        or "amazon_mx",
        "q": _limpia_query(q),
        "sin_familia": _limpia_query(sin_familia) is not None,
    }
    items = familias.productos(conn, filtros["plataforma"], filtros["q"], filtros["sin_familia"])
    return templates.TemplateResponse(
        request,
        "familias.html",
        {
            "pantalla": "familias",
            "items": items,
            "arbol": familias.arbol(conn, filtros["plataforma"]),
            "filtros": filtros,
        },
    )
