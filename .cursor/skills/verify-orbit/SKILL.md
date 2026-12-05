---
name: verify-orbit
description: Verifica las 21 rutas del dashboard web Jinja2 de Orbit como las toca un usuario, incluidos Resumen, Campanas, Oportunidades, Decisiones, Rendimiento, Catalogo, Salud y Configuracion. Usala para probar UI, regresiones o el camino real del dashboard, nunca el bind de produccion 10.13.13.1:8010.
---

# Verificar Orbit

Skill de control para el dashboard web de **Orbit**. El siguiente agente la lee en frio: lanza una instancia local, confirma que es la suya, conduce una pantalla como usuario, guarda evidencia y limpia solo lo que el arranco.

Produccion (`10.13.13.1:8010` / `127.0.0.1:8010` en goncloud) **no es el blanco**. Si el checkout no arranca, reporta el fallo y para: no parches producto.

Mantenimiento del mapa: `/maintain-verification-skill`.

## Entrevista (lo que hay en este repo)

- **Surface.** Dashboard HTML server-rendered (Jinja2), con 21 rutas documentadas en `features/README.md`. El sidebar (`aside.sidebar` + `nav#nav-secciones`) tiene Resumen `/`, Campanas `/campanas`, Oportunidades `/cortes`, Decisiones `/decisiones`, Rendimiento `/contribucion`, Catalogo `/precios`, Salud `/salud` y Configuracion `/settings` (Plataformas), `/settings/temporadas` y `/settings/goals`. Los cinco destinos agrupados abren `nav.subnavegacion`, donde el enlace exacto lleva `aria-current="page"`; Crear campanas `/campanas/nuevas` es una accion de Campanas. En movil, `nav.tab-bar` tiene cinco controles: Resumen, Campanas, Oportunidades, Decisiones y `button#nav-mas-toggle`; este controla `nav#nav-mas` (Rendimiento, Catalogo, Salud y Configuracion), con apertura, cierre, Escape y retorno de foco. El `<body>` lleva `data-pantalla`, el `<h1>` nombra la pantalla y `<title>` sigue `Orbit — Dashboard`. Chrome: `#btn-tema`, `html[data-tema]`, `#ciclo-resumen`. Secundario: JSON en `/api/dashboard/*`, `/api/reputacion/*` y `/api/fabrica/*`; el CLI no es la superficie de esta skill.
- **Run.** No hay `npm run dev`. El entorno Cursor deja Postgres 16 en `127.0.0.1:5432` con `orbit`/`orbit` via `.cursor/start.sh`. La app es `uvicorn app.main:app --host 127.0.0.1 --port <libre>`. Las pantallas HTML exigen `ORBIT_DSN_READ` (sin DSN → 503). `/health` no necesita DB. No hay seed de producto: esta skill crea una base desechable y siembra el fixture. Auth de lectura: ninguna (en prod el candado es VPN). Escritura (`POST /api/ads-optimizer/veto`) pide header `x-orbit-token`; **no la conduzcas** en el baseline de lectura.
- **Drive.** No hay Playwright/Cypress. El harness existente es curl (y TestClient en pytest). Receta: curl a las rutas HTML reales. Chrome headless captura canvases de Chart.js y comprueba por CDP geometria 390, foco y el menu Mas (con tope de 30s por captura en este entorno).
- **Observe.** HTML (`data-pantalla`, `aria-current="page"`, h2, chips, celdas), JSON gemelo `/api/dashboard/...` o `/api/reputacion/resumen`, headers CSP/`no-store`, screenshot, log de uvicorn en `/tmp/orbit-verify/<run_id>/`.
- **Isolate.** Si: otra base `orbit_verify_<run_id>` + otro puerto en `127.0.0.1`. El cluster 5432 se comparte. Nunca 8010 ni `10.13.13.1`. Rehusa conducir una instancia que esta skill no lanzo.

## Launch

Desde la raiz del repo:

```bash
chmod +x .cursor/skills/verify-orbit/helpers/orbit-verify
.cursor/skills/verify-orbit/helpers/orbit-verify launch
# el helper se reejecuta con .venv/bin/python (psycopg/uvicorn del repo)
```

Override: `ORBIT_VERIFY_RUN_ID=mi-run`, `ORBIT_VERIFY_PORT=18011` o `--port 18011` (default 18010; 8010 esta prohibido). `--force` reusa un `run_id` que ya tiene `state.json`.

Que hace, en orden:

1. Habla Postgres en `postgresql://orbit:orbit@127.0.0.1:5432/postgres`. Si no responde, corre `.cursor/start.sh` (idempotente) y reintenta.
2. `CREATE DATABASE orbit_verify_<run_id>` y aplica las SQL numeradas de esquema en `migrations/` (la cadena entera sin el parche de datos 0011 ni los archivos `_reversa_`, la misma regla que `tests/test_schema_docs.py`). 0001 no es re-runnable: por eso la base es nueva.
3. Siembra el fixture: campana `Campana A` (amazon_us, ENABLED), metrica D-15 (12.3400 / 45.6700 USD), goal de plataforma 25% (`goal_plataforma`), decision bid, corte `pending_veto` con search_term `zapato blanco`, evaluaciones de Productos y la configuracion valida de Precios usada por `test_precio_pantalla.py`. Precios queda 200 con cobertura vacia; no se siembran listings ni goals de precio.
4. Arranca `.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port <puerto>` con `ORBIT_DSN_READ` apuntando a esa base. No setea `ORBIT_PG_HOST` ni DSN de escritura.

**Listo cuando** `GET http://127.0.0.1:<puerto>/health` devuelve exactamente `{"status":"ok"}` y el helper imprime JSON con `base_url`, `pid`, `db`, `evidence_dir`. El mismo sello queda en `.cursor/skills/verify-orbit/evidence/<run_id>/launch-ready.txt`.

Scratch (se borra en cleanup): `/tmp/orbit-verify/<run_id>/state.json` y `uvicorn.log`.

**Teardown** (solo lo que este run arranco):

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify cleanup
```

## Doctor

Chequeo de solo lectura. Correrlo antes de conducir y otra vez si algo se ve raro.

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify doctor
```

Pasa solo si TODO esto es verdad:

- `base_url` es `http://127.0.0.1:<puerto>` y el puerto no es 8010 ni un host `10.13.13.1`.
- El `pid` del state vive y su `/proc/<pid>/cmdline` contiene `uvicorn` y `app.main:app`.
- `127.0.0.1:<puerto>` escucha y el inode del listener en `/proc/net/tcp` pertenece a ese pid.
- `GET /health` → `{"status":"ok"}`.
- `GET /` → 200, `data-pantalla="resumen"`, titulo Orbit, `Content-Security-Policy: default-src 'self'`, `Cache-Control` con `no-store`. Un 503 aqui significa DSN ausente o base muerta: no conduzcas.

El reporte se escribe en `.cursor/skills/verify-orbit/evidence/<run_id>/doctor.json`. Exit distinto de 0 = no conducir.

## Drive

Harness: **curl** (mismo transporte que `docs/DEPLOY.md` y que TestClient). Selectores reales de este repo, no ejemplos:

| Handle | Donde |
|---|---|
| `body[data-pantalla]` | identificador de cada una de las 21 rutas en `app/templates/base.html` |
| `aside.sidebar nav#nav-secciones`, `nav.subnavegacion`, `nav.tab-bar` | navegacion de escritorio, grupo activo y movil |
| `button#nav-mas-toggle[aria-controls="nav-mas"]`, `nav#nav-mas` | menu Mas en movil; Escape cierra y devuelve foco |
| `details.texto-extensible`, `.texto-extensible-contenido`, `summary` | texto secundario limitado a tres lineas en movil, expansion nativa sin JavaScript |
| `nav a[aria-current="page"]`, padre agrupado `[aria-current="true"]` | destino y seccion activos; href y aria-current deben pertenecer al mismo `<a>` |
| `html[data-tema]`, `button#btn-tema` | tema; el encabezado lleva la accion de la pantalla (o el paginador en Decisiones) y el boton de tema |
| `.accion-primaria[href="/campanas/nuevas"]` | accion Crear campanas, no una seccion del nav |
| `canvas#tendencia-amazon_us`, `button[data-tab-canal]`, `button[data-cifra]`, `table.tabla-canales`, `table#serie-amazon_us`, `script#datos-resumen` | Resumen |
| `form.buscador-campanas`, `details.filtros-campanas`, `details.grupo-campanas[data-grupo]`, `article.tarjeta-plataforma` | Campanas |
| `form.decisiones-filtros`, `section.decisiones-dia`, `details.decisiones-grupo`, `nav.paginador` | Decisiones |
| `section.salud-plataformas`, `article.salud-tarjeta`, `.salud-ciclos-barras`, `script#datos-skips-amazon_us` | Salud |
| `section.contribucion-plataformas`, `article.contribucion-tarjeta`, `.contribucion-rango` | Contribucion |
| `button[data-vetar]`, `form[data-veto]`, `form[data-bloqueo]` | Propuestas; no POST en baseline |
| `section.meli-ads[data-meli-ads]` | Propuestas → Mercado Libre Ads; solo con modo `live` |
| `section.oportunidad-resumen`, `section.oportunidad-contenido`, `section.oportunidad-detalle` | Oportunidades A2; selectores funcionales por ficha |
| `section.historial-resumen`, `section.rendimiento-resumen`, `section.catalogo-resumen`, `section.sistema-resumen` | superficies A2 por tarea |
| `form#fabrica-plan`, `#fabrica-plataforma`, `#fabrica-token` | Crear campanas; no POST crear/plan |
| `#settings-token`, `[data-settings-config]`, `[data-settings-goal]`, `[data-temporada]`, `[data-mes]` | Configuracion (Plataformas, Temporadas, Goals) |
| `#decisiones-producto`, `#pausa-producto`, `#productos-limites`, `#pausa-vivo` | Productos; el drive no POSTea las operaciones HTTP |
| `form.rep-toolbar`, `.tabla-reputacion`, `.rep-estrellas` | Reputacion |
| `#familias-arbol`, `#familias-productos`, `#familias-crear`, `#familias-asignar` | Familias; no POST en baseline |
| `#bloque-seguridad-<plataforma>`, `#bloque-cobertura-<plataforma>`, `#bloque-goals-<plataforma>` | Precios |
| `article.promo-grupo[data-promocion][data-ofertas]`, `#promos-simulador`, `#sim-producto`, `#sim-descuento`, `#sim-cargo`, `#sim-resultado`, `#promos-aviso-lectura`, `#promos-amazon-form`, `#promos-token` | Promociones; el drive no POSTea nada |
| `GET /api/dashboard/*`, `GET /api/reputacion/resumen`, `GET /api/fabrica/{catalogo,lotes}` | JSON gemelo cuando existe; no son endpoints de test |

La lista completa de selectores y estados vacios vive en `features/README.md` y sus 22 fichas. `drive-secundarias` verifica `/gasto-sin-venta`, `/busquedas-sin-venta`, `/keywords-danadas`, `/ruido`, `/donde-poner-el-dinero`, `/reputacion`, `/familias` y `/precios` con HTTP 200, `data-pantalla` y el enlace activo correcto; guarda un HTML por ruta y `secundarias/PROOF.json`.

Receta minima (tras doctor OK):

```bash
# Preferi ORBIT_VERIFY_RUN_ID si esta definido; si no, el state mas reciente
# por mtime (el mismo criterio que doctor / drive-campanas / _latest_run_id).
BASE=$(python3 -c "
import json, os, pathlib
root = pathlib.Path('/tmp/orbit-verify')
env = os.environ.get('ORBIT_VERIFY_RUN_ID')
if env:
    d = root / env
else:
    d = sorted((p for p in root.iterdir() if (p / 'state.json').is_file()),
               key=lambda p: p.stat().st_mtime)[-1]
print(json.loads((d / 'state.json').read_text())['base_url'])
")
curl -sS -D - "$BASE/" | tee /tmp/orbit-resumen.headers
curl -sS "$BASE/campanas" | tee /tmp/orbit-campanas.html
# El <a href="/campanas"> del nav es el camino de usuario. No saltes a un setter interno.
```

O la receta empaquetada de Campanas:

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify drive-campanas
```

O el pase completo (todas las pantallas del mapa):

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify maintain-verification-skill [--run-id ID] [--port 18010] [--force]
```

No uses coordenadas ni tab order. No conduzcas `POST /api/ads-optimizer/veto` en el baseline (token + `ORBIT_DSN_ADMIN`; es escritura).

## Evidence

Directorio nombrado (sobrevive cleanup):

```text
.cursor/skills/verify-orbit/evidence/<run_id>/
  launch-ready.txt
  doctor.json
  resumen/
    01-resumen.html
    02-series-amazon_us.json
    03-series-amazon_mx.json
    04-resumen.png
    PROOF.json
  campanas/
    01-resumen.html          # estado ANTES (accion: partir de /)
    02-campanas.html         # estado DESPUES (GET /campanas)
    02-campanas.headers.txt
    03-campanas.json         # lado JSON del mismo camino
    04-campanas.png          # canvas/table visibles
    05-campanas-filtro-mx.html
    PROOF.json
  decisiones/
    01-resumen.html
    02-decisiones.html
    03-decisiones.json
    PROOF.json
  salud/
    01-resumen.html
    02-salud.html
    03-salud.json
    04-salud.png
    PROOF.json
  contribucion/
    01-resumen.html
    02-contribucion.html
    03-contribucion.json
    04-contribucion.png
    05-contribucion-390.png
    PROOF.json
  cortes/
    01-resumen.html
    02-cortes.html
    03-cortes.json
    PROOF.json
  inertes/
    01-resumen.html
    02-inertes.html
    03-inertes.json
    PROOF.json
  fabrica/
    01-resumen.html
    02-fabrica.html
    03-catalogo-amazon_us.json
    04-lotes-amazon_us.json
    PROOF.json
  settings/
    01-resumen.html
    02-settings.html
    03-settings.json
    04-temporadas.html
    05-goals.html
    PROOF.json
  productos/
    01-productos-mx.html
    02-productos-mx.json
    PROOF.json             # y simulaciones/encendido 03..19
  secundarias/
    gasto-sin-venta.html
    busquedas-sin-venta.html
    keywords-danadas.html
    ruido.html
    donde-poner-el-dinero.html
    reputacion.html
    familias.html
    precios.html
    PROOF.json
```

Estandares de prueba:

- Camino de usuario real: nav HTML `/campanas`, no un fixture interno ni un endpoint solo-de-test.
- Captura accion + estado resultante (Resumen → Campanas), no solo la pantalla final.
- Efecto colateral: el JSON `/api/dashboard/campanas` debe listar la misma `Campana A` / `ENABLED` / `goal_plataforma` que el HTML.
- Mocks solo en el borde que el producto ya aisla (esta skill no habla con Amazon Ads; la semilla es el borde).
- No commitees secretos, `.env` ni datos de produccion. El fixture `Campana A` / `zapato blanco` no es dato vivo.

## Cleanup

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify cleanup --run-id <run_id>
```

Mata el **pid del state** (SIGTERM, luego SIGKILL). Nunca `pkill -f uvicorn`. DROP de la base `orbit_verify_<run_id>`. Borra `/tmp/orbit-verify/<run_id>/`. **No borra** `.cursor/skills/verify-orbit/evidence/<run_id>/`. Tras cleanup, confirma que ese directorio sigue ahi.

Si un intento falla a mitad, corre cleanup de ese run antes de relanzar.

## Helpers

Todos viven en `.cursor/skills/verify-orbit/helpers/orbit-verify` (ejecutable):

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify launch [--run-id ID] [--port 18010] [--force]
.cursor/skills/verify-orbit/helpers/orbit-verify doctor [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-resumen [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-campanas [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-decisiones [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-salud [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-contribucion [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-cortes [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-inertes [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-fabrica [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-settings [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-productos [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-promociones [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify drive-secundarias [--run-id ID]
.cursor/skills/verify-orbit/helpers/orbit-verify maintain-verification-skill [--run-id ID] [--port 18010] [--force]
.cursor/skills/verify-orbit/helpers/orbit-verify cleanup [--run-id ID]
```

Sin `--run-id` usa `ORBIT_VERIFY_RUN_ID` o el state mas reciente en `/tmp/orbit-verify/`.

## Alcance comprobado automaticamente

Quality CI ejecuta el pase completo sobre Postgres desechable y Chrome en Linux.
Una captura fallida hace fallar el pase. Los tests de regresion ejecutan los drives
contra el dashboard y Postgres reales; simulan solo transporte HTTP o fallos de Chrome.

El baseline tiene una campana y dos decisiones: comprueba el indicador de orden y
la primera pagina, pero NO demuestra orden relativo ni navegacion a una segunda
pagina. Esas comprobaciones necesitan ampliar la semilla; no se reportan como verificadas.
