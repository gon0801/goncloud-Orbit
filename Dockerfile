# Imagen de la app Orbit (API FastAPI + CLI de cron). Lockfile pinneado:
# `uv sync --frozen` falla si uv.lock no cubre pyproject.toml.
# Python 3.12 = requires-python del proyecto. El bind publico lo hace
# compose (127.0.0.1:8010:8000); 0.0.0.0 aqui es SOLO intra-contenedor
# (sin eso el port-map de Docker no alcanza uvicorn).
FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.11.11 /uv /uvx /bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_NO_DEV=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

COPY app ./app
COPY docs/evidencia/auto-05/medicion/piloto.json ./docs/evidencia/auto-05/medicion/piloto.json
COPY tools/fabrica_campanas.py ./tools/fabrica_campanas.py
COPY tools/jev_ads.py ./tools/jev_ads.py
COPY tools/jev_fichas.py ./tools/jev_fichas.py
# REPRICING 02 D.3/X.2/X.3: corren DENTRO del contenedor (sonda.sh,
# checklist.sh); sin estos COPY la sonda y la cobertura fallan ahi.
COPY tools/precio_sonda.py ./tools/precio_sonda.py
COPY tools/precio_cobertura.py ./tools/precio_cobertura.py
# AUTO-03 D.5: desplegar.sh y la prueba-real la corren DENTRO del contenedor.
COPY tools/auto03_verifica.py ./tools/auto03_verifica.py
# AUTO-04: replay de ubicaciones para la compuerta a live (spec seccion 9).
COPY tools/auto04_verifica.py ./tools/auto04_verifica.py
# P03: replay y madurez de la pausa economica v2 para la compuerta a live.
COPY tools/pausa_economica_verifica.py ./tools/pausa_economica_verifica.py

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
