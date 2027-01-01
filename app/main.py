"""Orbit — punto de entrada de la API.

Sistema nuevo desde cero (ver docs/CONTEXTO.md). Este modulo expone la app,
el healthcheck, el router de SOLO LECTURA del optimizador (3.2), el router de
ESCRITURA del optimizador (ORBIT 04 3.1: veto + reversas, token solo-header
via ORBIT_DSN_ADMIN), el router del dashboard (ORBIT 16: API + UI
server-rendered) y los headers de la UI (CSP default-src 'self' y
Cache-Control: no-store en el HTML — decision 12 del header de
plans/dashboard-01.md). El bind real 127.0.0.1:<puerto> lo hace el servicio
de deploy en 4.1, jamas 0.0.0.0.
"""

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.api import router as ads_optimizer_router
from app.api_common import mensaje_validacion
from app.api_dashboard import router as dashboard_router
from app.api_envios import router as envios_router
from app.api_fabrica import router as fabrica_router
from app.api_precios import router as precios_router
from app.api_precios_write import router as precios_write_router
from app.api_promos import router as promos_router
from app.api_promos_write import router as promos_write_router
from app.api_reputacion import router as reputacion_router
from app.api_temporada import router as temporada_router
from app.api_write import router as ads_optimizer_write_router
from app.api_write import router_familias, router_jev_bloqueo
from app.redaction import install_scrub_filter
from app.ui import pagina_error
from app.ui import router as dashboard_ui_router

logger = logging.getLogger(__name__)
install_scrub_filter(logger)


class _HeadersDashboard(BaseHTTPMiddleware):
    """CSP `default-src 'self'` + `Cache-Control: no-store` en las respuestas
    HTML del dashboard (decision 12 del header: XSS de dos contextos + cero
    assets externos). La API JSON no los necesita y no los recibe. /docs y
    /redoc quedan FUERA de la CSP (grok r2): cargan swagger/redoc desde CDN
    y la politica los dejaria en blanco — son superficie dev por tunel, no
    parte del contrato cero-CDN del dashboard."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if (response.headers.get("content-type") or "").startswith("text/html"):
            if not request.url.path.startswith(("/docs", "/redoc")):
                response.headers["Content-Security-Policy"] = "default-src 'self'"
            response.headers["Cache-Control"] = "no-store"
        if request.url.path.startswith("/static/"):
            # Tambien aplica a 304: las URLs sin version deben revalidarse.
            response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(title="Orbit", version="0.1.0")
app.add_middleware(_HeadersDashboard)
# Lib de graficas VENDOREADA (Chart.js 4.4.9, brief §6): cero CDN, el asset
# se sirve localmente (los templates jamas referencian hosts externos).
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(ads_optimizer_router)
app.include_router(ads_optimizer_write_router)
app.include_router(temporada_router)
app.include_router(router_familias)
app.include_router(router_jev_bloqueo)
app.include_router(dashboard_router)
app.include_router(precios_router)
app.include_router(precios_write_router)
app.include_router(fabrica_router)
app.include_router(reputacion_router)
app.include_router(envios_router)
app.include_router(promos_router)
app.include_router(promos_write_router)
app.include_router(dashboard_ui_router)


@app.exception_handler(RequestValidationError)
async def _validacion_en_espanol(_request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": mensaje_validacion(exc.errors())})


def _es_pagina(request: Request) -> bool:
    """Las paginas HTML reciben pagina de error; API, salud y estaticos no."""
    ruta = request.url.path
    return not (
        ruta == "/health"
        or ruta.startswith(("/api/", "/static/", "/docs", "/redoc", "/openapi.json"))
    )


@app.exception_handler(StarletteHTTPException)
async def _http_en_paginas(request: Request, exc: StarletteHTTPException):
    if _es_pagina(request) and exc.status_code >= 500:
        logger.warning("pagina %s respondio %s: %s", request.url.path, exc.status_code, exc.detail)
        return pagina_error(request, exc.status_code)
    return JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers
    )


@app.exception_handler(Exception)
async def _error_en_paginas(request: Request, exc: Exception):
    logger.exception("fallo al atender %s: %s", request.url.path, exc)
    if _es_pagina(request):
        return pagina_error(request, 500)
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
