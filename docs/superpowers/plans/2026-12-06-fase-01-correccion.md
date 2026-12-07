# Correccion de Fase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dejar `origin/master` en verde sobre la suite completa, las migraciones, el rollback de despliegue y el arranque real, sin ocultar fallos ni convertir pruebas en expectativas artificiales.

**Architecture:** Corregir primero los puntos de migracion incoherentes y los riesgos de rollback; despues, reutilizar los fixtures canonicos y actualizar contratos solo cuando el comportamiento nuevo este probado e intencionalmente aceptado. Cada bloque cierra con pruebas rojas antes y verdes despues, sin tocar produccion ni plataformas externas.

**Tech Stack:** Python 3.12, `uv run --frozen`, PostgreSQL 16 desechable, psycopg 3, FastAPI, pytest, Ruff, pre-commit, shell, `verify-orbit`.

**Spec:** `AGENTS.md`, `docs/CONTEXTO.md`, `verify/Launch.md`, `.cursor/skills/verify-orbit/SKILL.md` y el inventario medido de 85 fallos incluido en este plan.

## Evidencia de partida

Base exacta: `aed44bdce1dac362c6987a7c9677aa58b0763cce` (`origin/master`).

- Ruff: PASS.
- `ruff format --check app tests tools`: 654 archivos, PASS.
- `pre-commit run --all-files`: secretos y conflictos, PASS.
- 109 migraciones canonicas: PASS; 111 tablas base (109 antes de una eventual `0112_*` de Task 7).
- `verify-orbit launch` y `doctor`: `ok: true`.
- Suite: **7,596 passed, 85 failed, 0 skipped** en 993.64 segundos.
- El commit solo tiene `ai-review-publish`; no existe una compuerta CI que ejecute esta suite.

Los conteos por bloque suman exactamente los 85 fallos: 11 + 43 + 3 + 2 + 9 + 4 + 5 + 5 + 3 = 85.

## Global Constraints

- Trabajar en una rama nueva creada desde `origin/master`, nunca sobre la copia local atrasada ni sobre `master` directamente.
- Antes de Task 1, revisar este plan con un modelo distinto al implementador. Solo un hueco capaz de causar un P0/P1 bloquea la aprobacion; maximo 3 rondas.
- No escribir en produccion, Amazon, Mercado Libre ni servicios vecinos. Toda base sera desechable y todo HTTP externo estara simulado.
- Regla 9: conservar la salida roja anterior y la verde posterior de cada bloque. No modificar una expectativa sin demostrar primero que el nuevo comportamiento es intencional.
- Preferir `tests.helpers.pg.db_desde_template` y `migraciones_canonicas` sobre listas de migraciones mantenidas a mano. Los fixtures que prueban un esquema historico deben declarar un punto legal del grafo.
- No anadir tablas ficticias ni respuestas de dobles solo para ocultar una consulta legitima. Un doble debe reflejar el contrato real o la prueba debe moverse a PostgreSQL canonico.
- No cambiar comportamiento de producto cuando el fallo quede explicado por un fixture obsoleto. Si el camino canonico tambien falla, corregir la raiz en producto.
- Python 3.12, Ruff con `line-length=100`, espanol sin acentos en codigo y comentarios, `Decimal` para dinero, ausencias como `None`.
- No anadir dependencias. No hacer refactors transversales ni subir techos de lineas para acomodar una correccion.
- No desplegar ni ejecutar operaciones destructivas. `graphify update .` solo si cambia codigo; no commitear ruido generado.
- Cada tarea termina con su conjunto dirigido en verde y un commit propio. La suite completa y el cierre final no se ejecutan hasta que Tasks 1-9 esten integrados y revisados.

## Matriz de fallos y comprobacion

| Frontera | Nivel de medicion | Fallo transitorio, vacio o acceso rechazado | Dependencia apagada o lectura incompleta | Cambio de modo, cierre o reinicio | Prueba de entrada real |
|---|---|---|---|---|---|
| Despliegue y rollback | Por migracion y por foto completa de esquema | `psql` falla: detener; nunca marcar `revertido` | Base inicial ilegal o parcial: abortar fixture; no aceptar diferencias | Reintentar rollback debe converger al mismo estado | `tools/despliegue/desplegar.sh`, `tools/despliegue/rollback.sh`, `tests/test_despliegue_motor.py` |
| Templates y migraciones | Por base, migracion y sesion de tests | Migracion fallida: borrar DB; no reutilizar template parcial | Esquema faltante se representa como fallo de fixture, no como fila inventada | Limpiar templates antes de eliminar roles globales | `tests.helpers.pg.asegurar_template`, `db_desde_template`, `limpiar_templates` |
| API y cliente Ads | Por metodo y ruta | 401/403: sin escritura ni falso exito; respuesta vacia no es confirmacion | Ruta no autorizada: default-deny | Reintentos conservan autenticacion y allowlist | `app.main:app`, `AdsWriteClient._mutate`, `test_api.py`, `test_cierre_campana.py` |
| Harvest | Por job, cola y decision | Error de lectura: pendiente reconciliable; cero duplicados | Sin tabla por fixture ilegal: corregir fixture, no ignorar el UPDATE | Reinicio conserva sello y no repite POST | `app.apply_cola.libera_vencidos`, `app.apply_harvest.aplica_harvest` |
| MeLi y Promociones | Por listing, accion y estado | Timeout/429/500: reconciliar; 401/403: detener; vacio no es exito | Sin cliente o precio: skip visible o aborto, nunca precio inventado | Reinicio no repite PUT y conserva el estado durable | `tools.precio_sonda._corre`, `app.promos.acciones`, `app.promos.meli.ingesta_promos` |
| Ingesta operativa | Por plataforma, trabajo y dia | Reintento transitorio acotado; acceso rechazado detiene | Sin tabla o archivo: fallo visible; no `NO MEDIDO` convertido en OK | Reanudar no duplica ingesta ni oculta rollback pendiente | `app.ads.diario`, `docs/evidencia/ingesta-01/ejecucion/D.1/*.sh` |
| Notificaciones y UI | Por plataforma y clase de aviso | Una clase fallida no impide las demas | Datos faltantes siguen `None`/raya; no cero | Reintento no duplica envio | `app.notifica_campanas.avisar_campanas`, `app.ui_campanas.presenta_campanas` |

---

### Task 1: Restaurar un punto legal de esquema para los 11 fallos de rollback

**Files:**
- Modify: `tests/test_despliegue_motor.py:1-17` (docstring), `tests/test_despliegue_motor.py:278-297` (receta Fm en `_crea_repo`), `tests/test_despliegue_motor.py:351-399` (fixture `banco`)
- Modify solo si la receta ya esta en `ok` y un objeto real no revierte: `tools/despliegue/rollback.sh`
- Test: `tests/test_despliegue_motor.py`

**Interfaces:**
- Consumes: `Servidor`, `_inicial(s)`, `Servidor.huella_esquema()`, `tools/despliegue/{desplegar,rollback}.sh`, `tests.helpers.pg.migraciones_canonicas`.
- Produces: un punto legal con base 0001..0075 y receta Fm con todas las canonicas >= 0076, y la propiedad `_inicial(s) == inicial` despues de cada rollback.

**Diagnostico medido:** la foto inicial tiene 4,107 filas de esquema y la final 4,105. La reversa elimina `v_cambio_bid.episodio_id`, `v_cambio_bid.motivo_temporada` y los motivos posteriores del CHECK; el fixture excluye `_temporada01_` pero incluye migraciones posteriores que dependen de ellas.

- [ ] **Step 1: Reproducir y guardar el rojo**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_despliegue_motor.py --tb=short
```

Expected: 11 FAILED relacionados con rollback; `estado_diario == "revertido"` no basta porque la foto de esquema difiere.

- [ ] **Step 2: Hacer fallar primero la precondicion legal del fixture**

Agregar a `banco` una asercion de forma que el fixture actual no pueda continuar:

```python
columnas = {
    fila[0]
    for fila in conn.execute(
        "SELECT table_name || '.' || column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'v_cambio_bid'"
    )
}
assert ("v_cambio_bid.episodio_id" in columnas) == (
    conn.execute("SELECT to_regclass('public.temporada_episodio') IS NOT NULL").fetchone()[0]
)
```

Run nuevamente el archivo. Expected: el fixture actual falla la precondicion porque contiene las columnas sin la tabla de la migracion 0093.

- [ ] **Step 3: Fijar un punto legal con el mismo umbral numerico que `migraciones_de`**

`migraciones_de` (`tools/despliegue/comun.sh:194-209`) aplica por umbral numerico todas las migraciones `>= 0076` que trae el SHA. Si la base se corta en 0075 y Fm solo trae `_auto03_`, `_orbit07_`, `_claridad01_` y `_temporada01_`, la receta aplica 0076-0082 y salta a `0092_temporada01_margen_vigente.sql`, que lee `v_ledger_cargo` creada en `0086_arreglos02_cargos.sql:29`; nada trae 0083-0091 y `psql -1` de desplegar revienta. El prefijo 0001..0075 solo es legal si TODO lo posterior viaja en la receta.

Definir `_numero` una sola vez a nivel de modulo y usar el mismo umbral en los dos lados. En `banco`, base cortada por numero:

```python
from tests.helpers.pg import migraciones_canonicas

def _numero(ruta: Path) -> int:
    return int(ruta.name[:4])

for ruta in migraciones_canonicas():
    if _numero(ruta) >= 76:
        break
    conn.execute(ruta.read_text(encoding="utf-8"))
```

En `_crea_repo`, Fm con el mismo umbral, sin filtrar por familia:

```python
reales = {
    f"migrations/{p.name}": p.read_text(encoding="utf-8")
    for p in migraciones_canonicas()
    if _numero(p) >= 76
}
```

Eliminar los globs `*_auto03_*`, `*_orbit07_*`, `*_claridad01_*`, `*_temporada01_*` y el filtro por esos nombres en `banco`; asi el umbral de la base y el de la receta coinciden con `migraciones_de` y ninguna migracion se aplica dos veces ni se salta. Antes del cambio, comprobar que cada canonica `>= 0076` trae su `_reversa_` y no trae `BEGIN`/`COMMIT` propio (37 migraciones al medir sobre `aed44bdc`); `migraciones_de` aborta si falta cualquiera de las dos. Actualizar el docstring del archivo: base 0001..0075 y Fm con todas las canonicas `>= 0076`, no las cuatro familias. La reversa debe devolver exactamente ese estado y no se cambian las expectativas de las 11 pruebas.

- [ ] **Step 4: Exigir la receta en `ok` antes de comparar la foto completa**

Run: el comando de Step 1.

Expected: los 11 escenarios con `motor('Fm') == 'ok'` y despues PASS con `_inicial(s) == inicial`, incluidos columnas, constraints, triggers y ACL.

Orden obligatorio:

1. Si `motor('Fm') != 'ok'`: imprimir `MIGS` y el error de `psql`, corregir el fixture (base o receta) y repetir. Una diferencia causada por el fixture no se corrige en `rollback.sh` ni en `desplegar.sh`.
2. Solo con la receta en `ok`, si queda una diferencia: imprimir unicamente `Counter(inicial) - Counter(despues)` y `Counter(despues) - Counter(inicial)`, corregir el objeto exacto en `rollback.sh` y repetir.
3. No ampliar la receta a produccion ni borrar objetos para forzar igualdad.

- [ ] **Step 5: Commit**

Commit del fixture limpio. Agregar `rollback.sh` solo si el Step 4 demostro, con la receta en `ok`, que el defecto real esta en la reversa:

```bash
git add tests/test_despliegue_motor.py
# solo si Step 4 demostro un defecto real de la reversa:
# git add tools/despliegue/rollback.sh
git commit -m "fix(despliegue): restaura esquema legal y completo tras rollback"
```

---

### Task 2: Eliminar el esquema F2 mantenido a mano para los 43 fallos de Harvest

**Files:**
- Modify: `tests/test_fabrica_f2.py:47-116`
- Test: `tests/test_fabrica_f2.py`
- Test: `tests/test_fabrica_f2_visibilidad.py`
- Test: `tests/test_fabrica_f2_hermanas.py` (30 fallos)
- Test: `tests/test_fabrica_f2_biblioteca.py` (10 fallos)
- Test: `tests/test_harvest_destino.py` (3 fallos)

**Interfaces:**
- Consumes: `tests.helpers.pg.db_desde_template(prefijo, autocommit=True)`.
- Produces: `db_f2(prefijo)` como context manager que cede una conexion real con el esquema canonico completo; los consumidores no cambian.

- [ ] **Step 1: Reproducir el rojo agrupado**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_fabrica_f2.py tests/test_fabrica_f2_visibilidad.py \
  tests/test_fabrica_f2_hermanas.py tests/test_fabrica_f2_biblioteca.py \
  tests/test_harvest_destino.py --tb=short
```

Expected: los 43 FAILED medidos, mas los que agreguen `test_fabrica_f2.py` y `test_fabrica_f2_visibilidad.py` al compartir `db_f2` (registrar el conteo exacto de la corrida); la causa comun visible es `psycopg.errors.UndefinedTable: relation "temporada_efecto" does not exist`. El criterio de cierre es 0 FAILED en los cinco archivos.

- [ ] **Step 2: Reemplazar `ORDEN_F2` por el template canonico**

Borrar `ORDEN_F2` y el bucle manual de migraciones. Mantener la firma publica:

```python
from tests.helpers.pg import db_desde_template

@contextmanager
def db_f2(prefijo: str):
    with db_desde_template(prefijo, autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        yield conn
```

Conservar `SET TIME ZONE 'UTC'`: los 43 fallos y las invariantes de tiempo dependen de que la sesion del fixture siga en UTC, igual que hoy. No anadir `0093_temporada01_episodio.sql` como parche aislado: volveria a dejar una lista parcial lista para romperse con la siguiente dependencia.

- [ ] **Step 3: Ejecutar los cinco archivos**

Run: el comando de Step 1.

Expected: 0 FAILED. Las entradas reales `app.apply_cola.libera_vencidos` y `app.apply_harvest.aplica_harvest` deben cerrar con el esquema canonico, sin `UndefinedTable`, duplicados ni cambios en las expectativas de negocio.

- [ ] **Step 4: Commit**

```bash
git add tests/test_fabrica_f2.py tests/test_fabrica_f2_visibilidad.py \
  tests/test_fabrica_f2_hermanas.py tests/test_fabrica_f2_biblioteca.py \
  tests/test_harvest_destino.py
git commit -m "test(harvest): usa esquema canonico completo en fixtures F2"
```

---

### Task 3: Actualizar tres contratos cuyo comportamiento nuevo ya esta probado

**Files:**
- Modify: `tests/test_api.py:625-665`
- Modify: `tests/test_cierre_campana.py:476-575`
- Modify: `tests/test_compose_deploy.py:289-308`
- Test: `tests/test_meli_ads_modo.py`

**Interfaces:**
- Consumes: OpenAPI de `app.main:app`, `AdsWriteClient.crear_campana`, `AdsWriteClient.ajustar_campana`, `AdsWriteClient.cambiar_estado_campana`, `MUTATION_REQUEST_TYPES`, `Dockerfile`.
- Produces: un contrato que sella los tres caminos a `/sp/campaigns` (POST solo creacion, PUT solo ajuste o cambio de estado, `state` solo en el cambio de estado) y registra todas las CLI de la imagen.

- [ ] **Step 1: Ejecutar los tres rojos por separado**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_api.py::test_superficie_ads_optimizer_sellada_get_mas_escrituras_autenticadas \
  tests/test_cierre_campana.py::test_cero_ruta_sp_campaigns_en_camino_de_escritura \
  tests/test_compose_deploy.py::test_dockerfile_copia_las_cli_que_corren_dentro_del_contenedor
```

Expected: 3 FAILED por la ruta MeLi ausente en la expectativa, el contrato de `/sp/campaigns` que no conoce los tres metodos, y `tools/auto04_verifica.py` adicional.

- [ ] **Step 2: Registrar la ruta MeLi intencional**

Agregar a `SUPERFICIE_ADS_OPTIMIZER`:

```python
("/api/ads-optimizer/meli-ads/propuestas/{propuesta_id}/descartar", "post"),
```

La ruta ya tiene 401 sin token y 404/409/200 cubiertos en `tests/test_meli_ads_modo.py`; no se relaja autenticacion.

- [ ] **Step 3: Sellar los tres caminos a `/sp/campaigns` con su evidencia**

`app/ads/write.py` ya escribe campana por tres metodos. El contrato debe nombrarlos a los tres, no solo a `ajustar_campana`:

| Metodo | Verbo y ruta | Evidencia en el repo |
|---|---|---|
| `crear_campana` | `POST /sp/campaigns` | Sonda del 2026-09-09 (lote web-923cb2) y probe 2.5 del 2026-08-26, citados en `app/ads/write.py:130-138`; `docs/evidencia/arreglos-05/D/caminos.md` |
| `ajustar_campana` | `PUT /sp/campaigns` sin `state` | BIDS 02 V.0 (2026-10-10), `app/ads/write.py:674-691` y `LLAVES_CUERPO_PUT`; el docstring de C.5 prohibe `state` en este PUT |
| `cambiar_estado_campana` | `PUT /sp/campaigns` con `state` | Camino vivo de la fabrica: `docs/evidencia/arreglos-05/D/caminos.md:54` y camino 2, `app/fabrica_motor.py:693`, `tests/test_arreglos05_d_write.py:245-259` |

Si al reproducir falta evidencia de intencion para el PUT con `state`, corregir el producto (quitar `state` de ese camino y usar el metodo sellado), nunca ampliar el test.

En `_solo_put_sellado_en_write`, renombrado a `_solo_campanas_selladas_en_write`, registrar los rangos de los tres metodos:

```python
rangos = {"crear_campana": set(), "ajustar_campana": set(), "cambiar_estado_campana": set()}
for nodo in ast.walk(arbol):
    if isinstance(nodo, ast.FunctionDef) and nodo.name in rangos:
        rangos[nodo.name].update(range(nodo.lineno, (nodo.end_lineno or nodo.lineno) + 1))
```

Para cada `_mutate` constante a `/sp/campaigns` (`verbo, ruta = nodo.args[0].value, nodo.args[1].value`):

```python
if verbo == "POST":
    assert nodo.lineno in rangos["crear_campana"], (
        f"{rel}:{nodo.lineno} POST a campana fuera de crear_campana"
    )
elif verbo == "PUT":
    assert nodo.lineno in (
        rangos["ajustar_campana"] | rangos["cambiar_estado_campana"]
    ), f"{rel}:{nodo.lineno} PUT a campana fuera de los metodos sellados"
else:
    raise AssertionError(f"{rel}:{nodo.lineno} verbo no sellado en campana: {verbo}")
```

Conservar la prohibicion de `state` solo para el rango de `ajustar_campana` menos su docstring:

```python
for n in sorted(rangos["ajustar_campana"] - docstring_ajustar_campana):
    assert '"state"' not in lineas[n - 1], f"{rel}:{n} mete state al PUT de ajuste"
```

Alinear el chequeo por linea (hoy `tests/test_cierre_campana.py:557-569`) para que el allowlist admita exactamente dos formas de campana, `("POST", "/sp/campaigns")` y `("PUT", "/sp/campaigns")`, mas el contenedor `"/sp/campaigns": "campaigns"`; y para que las lineas dentro de los tres rangos o sus docstrings sean las unicas que nombran `/sp/campaigns`. Cualquier otra linea sigue en `AssertionError`. No permitir `POST` fuera de `crear_campana` ni un tercer verbo.

- [ ] **Step 4: Registrar la CLI AUTO-04 ya copiada**

Agregar `"tools/auto04_verifica.py"` al conjunto esperado del Dockerfile. Confirmar antes con `git show HEAD:Dockerfile` que la linea `COPY tools/auto04_verifica.py ./tools/auto04_verifica.py` existe.

- [ ] **Step 5: Repetir y commit**

Run: el comando de Step 1 mas `uv run --frozen --python 3.12 python -m pytest -q tests/test_meli_ads_modo.py`.

Expected: todos PASS.

```bash
git add tests/test_api.py tests/test_cierre_campana.py tests/test_compose_deploy.py \
  tests/test_meli_ads_modo.py
git commit -m "test(contratos): registra creacion, ajuste y estado de campana, descarte MeLi y CLI AUTO-04"
```

---

### Task 4: Completar el doble de configuracion en las dos revalidaciones

**Files:**
- Modify: `tests/test_d3_adversary.py:361-578`
- Test: `tests/test_d3_adversary.py`

**Interfaces:**
- Consumes: `app.db._SQL_CONFIG_VIGENTE`, `temporada_io.cerca_plataforma`, `apply_harvest_reconciliacion.revalida_harvest`.
- Produces: un doble `Memoria` que responde la configuracion real y conserva el objetivo congelado de cada prueba.

- [ ] **Step 1: Reproducir los dos `KeyError`**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_d3_adversary.py -k revalidacion_harvest_respeta_target_del_goal
```

Expected: 2 FAILED con `KeyError: 'SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1'`.

- [ ] **Step 2: Responder la consulta canonica, sin desactivar Temporada en producto**

Importar `_SQL_CONFIG_VIGENTE` de `app.db` y agregar al diccionario `filas`:

```python
_SQL_CONFIG_VIGENTE: [(1, {})],
```

El diccionario vacio representa la ausencia real de `ads_temporada_amazon_mx`; `cerca_plataforma` debe devolver ausencia de cerca y la revalidacion debe continuar con el goal congelado. No se agrega una respuesta ficticia de `live`.

- [ ] **Step 3: Repetir y commit**

Run: el comando de Step 1.

Expected: ambos valores `21.08` y `100` PASS sin cambiar el target ni la asercion economica.

```bash
git add tests/test_d3_adversary.py
git commit -m "test(harvest): responde config vigente en doble de revalidacion"
```

---

### Task 5: Reparar los nueve fallos de ingesta y despliegue operativo

**Files:**
- Modify: `docs/evidencia/ingesta-01/ejecucion/D.1/archivos.txt`
- Modify: `tests/test_ingesta01_d1_checklist.py`
- Modify: `tests/test_ingesta01_d1_desplegar.py`
- Modify: `tests/test_ingest_diario.py`
- Modify: `tests/test_fase2_integraciones.py`
- Modify si el artefacto real tambien falla: `docs/evidencia/ingesta-01/ejecucion/D.1/checklist.sh`, `desplegar.sh`

**Interfaces:**
- Consumes: `archivos.txt`, `tools/despliegue/crontab-orbit.txt`, `app.ads.diario`, `api_dashboard.chrome`, `_avisar_resumen_precio`.
- Produces: inventario de archivos existente en el SHA, comparaciones de cron vigentes y fixtures con tablas canonicas.

- [ ] **Step 1: Reproducir el grupo**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_ingesta01_d1_checklist.py tests/test_ingesta01_d1_desplegar.py \
  tests/test_ingest_diario.py tests/test_fase2_integraciones.py --tb=short
```

Expected: 9 FAILED: cuatro checklist, tres desplegar, un plazo de ingesta y un contrato Chrome/precio.

- [ ] **Step 2: Retirar el archivo inexistente del inventario**

Borrar `app/reputacion_clientes.py` de `archivos.txt`: no existe en `aed44bdc`. Conservar `app/reputacion.py`, `app/reputacion_alertas.py` y `app/reputacion_plan.py`, que si existen. `git show <SHA>:<cada linea>` debe terminar sin `fatal`.

- [ ] **Step 3: Alinear los patrones de cron con la fuente actual**

Actualizar `PATS` y los dobles para que representen exactamente `tools/despliegue/crontab-orbit.txt` y la tabla vigente de `docs/DEPLOY.md`, incluidos los trabajos actuales. Eliminar la duplicacion manual cuando pueda derivarse de esa tabla; no ajustar el resultado esperado `orbit_igual_tabla` a `False` para esconder una divergencia real.

- [ ] **Step 4: Migrar el fixture de ingesta a esquema canonico**

Sustituir el esquema parcial de `conn_pg` por `db_desde_template`, conservando el reloj falso y el doble HTTP. La prueba debe ejecutar el reintento hasta `PLAZO_SONDEO_SEGUNDOS` y devolver 1; los warnings `relation "ads_ingest_incident" does not exist` deben desaparecer.

- [ ] **Step 5: Resolver el contrato Chrome/precio segun el comportamiento actual**

En `test_chrome_y_resumen_precio_no_sella_con_canal_apagado`, comparar las claves devueltas por `api_dashboard.chrome` con el contrato vigente y confirmar que `_avisar_resumen_precio` no sella un canal apagado. Si la forma nueva es intencional, actualizar solo esa forma; conservar una asercion explicita de que no hay sello. Si el sello ocurre, corregir producto y mantener la prueba roja hasta impedirlo.

- [ ] **Step 6: Repetir y commit**

Run: el comando de Step 1.

Expected: 0 FAILED y `git show` sin archivos inexistentes.

```bash
git add docs/evidencia/ingesta-01/ejecucion/D.1 tests/test_ingesta01_d1_checklist.py \
  tests/test_ingesta01_d1_desplegar.py tests/test_ingest_diario.py \
  tests/test_fase2_integraciones.py
git commit -m "fix(ingesta): alinea inventario, cron y fixtures con el despliegue actual"
```

---

### Task 6: Cerrar los cuatro fallos de precios MeLi sin debilitar las guardas

**Files:**
- Modify: `tests/test_precio02_cobertura_meli.py`
- Modify: `tests/test_precio02_escenario_meli.py`
- Modify: `tests/test_precio02_sonda_meli.py`
- Modify: `tests/test_precio_pantalla.py`
- Modify si falla el camino canonico: `tools/precio_cobertura.py`, `tools/precio_sonda.py`, `app/estimacion_ingest.py`, `app/precio/cambios.py`

**Interfaces:**
- Consumes: CLI real de cobertura, `MercadoMeli`, `tools.precio_sonda._corre`, `ejecutar_ingesta`.
- Produces: dobles con la interfaz viva, PUT con `variations`, skip visible sin cliente y cobertura fail-closed.

- [ ] **Step 1: Reproducir cada fallo**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_precio02_cobertura_meli.py::test_meli_faltan_es_falla \
  tests/test_precio02_escenario_meli.py::test_ingesta_meli_sin_cliente_salta_meli_y_sigue \
  tests/test_precio02_sonda_meli.py::test_corre_meli_real_manda_put_con_variations \
  tests/test_precio_pantalla.py::test_r1_a1_no_confirmado_avisa_en_corrida_real
```

Expected: 4 FAILED: codigo de cobertura incorrecto, skip ausente, `_Lector.get_lista` faltante y aviso no emitido.

- [ ] **Step 2: Usar la CLI y el puerto reales en los dobles**

Actualizar `_tool` con los argumentos aceptados por `tools/precio_cobertura.py --help`; la lista pausada despues de la corrida debe producir `faltan_en_catalogo` y salida de falla, no error de uso.

Implementar en `_Lector` el metodo `get_lista` que `MercadoMeli` usa realmente, devolviendo las dos variaciones `101` y `102`. Mantener las aserciones exactas de PUT: no `price` raiz, ida con cuerpo `{"variations": [{"id": 101, "price": 979.12}, {"id": 102, "price": 979.12}]}` y vuelta con el mismo formato a `979.11`.

- [ ] **Step 3: Conservar skip y aviso como comportamiento observable**

Sin cliente MeLi, `ejecutar_ingesta` debe marcar el skip visible y continuar Amazon. El escenario `no_confirmado` debe emitir su aviso en la corrida real. Si cualquiera falta tambien con dobles alineados, corregir la rama de producto; no convertir el skip en exito silencioso ni eliminar la asercion.

- [ ] **Step 4: Repetir y commit**

Run: el comando de Step 1.

Expected: 4 PASS; cero HTTP vivo y cero precios inventados.

```bash
git add tests/test_precio02_cobertura_meli.py tests/test_precio02_escenario_meli.py \
  tests/test_precio02_sonda_meli.py tests/test_precio_pantalla.py \
  tools/precio_cobertura.py tools/precio_sonda.py app/estimacion_ingest.py app/precio/cambios.py
git commit -m "fix(precios): alinea dobles MeLi y conserva skip, cobertura y avisos"
```

---

### Task 7: Restaurar la maquina de estados de las cinco pruebas de Promociones

**Files:**
- Modify: `tests/test_promociones01_p6_aplicar.py`
- Modify: `tests/test_promociones01_p6_esquema.py`
- Modify: `tests/test_promociones01_p7_cierre.py`
- Modify si el diseno vigente lo exige y no alcanza la regla Python: `app/promos/acciones.py`, `app/promos/meli.py`
- Nuevo solo si el SQL debe cambiar: `migrations/0112_*.sql` con cabecera `-- sonda-aplicada:` y `migrations/0112_reversa_*.sql`
- No modificar: `migrations/0110_promociones01_acciones.sql`, `migrations/0111_promociones02_actor.sql` ni sus reversas (ya aplicadas en produccion)

**Interfaces:**
- Consumes: `acciones.crea_salir`, `acciones.aplicar_accion`, `ingesta_promos`, trigger `promo_accion_sella_transicion`.
- Produces: espera de cinco minutos, cierre durable y estados `observada_activa`/`observada_no_activa` coherentes con el diseno.

- [ ] **Step 1: Reproducir los cinco rojos**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_promociones01_p6_aplicar.py::test_huerfana_de_seis_minutos_se_cierra_y_de_uno_espera \
  tests/test_promociones01_p6_esquema.py::test_huerfana_solo_despues_de_cinco_minutos \
  tests/test_promociones01_p7_cierre.py --tb=short
```

Expected: 5 FAILED: una huerfana nueva no espera, el trigger no rechaza el cierre temprano y tres cierres terminan en estados incorrectos.

- [ ] **Step 2: Contrastar cada estado con el diseno vigente**

Leer `docs/superpowers/plans/2026-12-05-promociones-02.md` y las funciones reales. Mantener estas reglas: una accion de un minuto no se cierra ni permite otra salida; una de seis minutos puede cerrarse; una ventana observada termina `observada_activa`; una salida sin descuento termina `observada_no_activa`; el commit es visible desde otra conexion.

- [ ] **Step 3: Descartar fixture y regla Python antes de tocar SQL**

La guarda de cinco minutos sigue presente en `0110:191` y `0111:90`. Primero reproducir con timestamps coherentes: si solo los fixtures usan instantes incompatibles, corregir los fixtures sin tocar la regla; si la regla Python (`crea_salir` y el cierre en `ingesta_promos`) cambio, corregirla ahi.

Solo si el trigger realmente perdio la guarda, el cambio de SQL va en una migracion NUEVA `0112_*.sql` con su cabecera `-- sonda-aplicada:` y su `0112_reversa_*.sql` (`tools/despliegue/comun.sh:205-208` exige ambas). `0110` y `0111` ya estan aplicadas en produccion (`docs/evidencia/promociones-01/despliegue/ola4-s5-p6.md:117`; `docs/evidencia/promociones-02/despliegue/ola2-c-s8.md:62`): el motor decide por la sonda de cabecera, asi que editarlas en sitio dejaria produccion con la funcion vieja y, si la sonda da `f`, desplegar intentaria reaplicar migraciones no re-ejecutables. No crear otra maquina de estados ni actualizar `aceptada`/`observada_*` por conveniencia.

- [ ] **Step 4: Repetir y commit**

Run: el comando de Step 1 mas `tests/test_promociones01_p6_cierre.py`.

Expected: todos PASS; ninguna accion nueva queda atorada y ninguna huerfana temprana se borra.

```bash
git add tests/test_promociones01_p6_aplicar.py tests/test_promociones01_p6_esquema.py \
  tests/test_promociones01_p7_cierre.py tests/test_promociones01_p6_cierre.py \
  app/promos/acciones.py app/promos/meli.py
# solo si Step 3 creo la migracion nueva:
# git add migrations/0112_*.sql migrations/0112_reversa_*.sql
git commit -m "fix(promociones): restaura espera y cierre durable de acciones"
```

---

### Task 8: Alinear notificaciones, Temporada y tarjetas con tipos reales

**Files:**
- Modify: `tests/test_notifica.py:1802-1918`
- Modify: `tests/test_temporada01_a.py` (caso `test_temporada01_a_estado_de_baja_con_mantener_pausada`)
- Modify: `tests/test_ui.py` (caso `test_tarjeta_varios_targets_no_inventa_uno_y_none_no_suma_parcial`)
- Modify si el camino real contradice el contrato: `app/notifica_campanas.py`, `app/dashboard_temporada.py`, `app/ui_campanas.py`

**Interfaces:**
- Consumes: `FilaUbicacion`, `FilaCampana`, `avisar_campanas`, `temporada_estado`, `presenta_campanas`.
- Produces: fixtures con la forma de datos actual, aislamiento de fallos por plataforma y ausencias sin ceros.

- [ ] **Step 1: Reproducir los cinco rojos**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_notifica.py -k avisar_campanas
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_temporada01_a.py::test_temporada01_a_estado_de_baja_con_mantener_pausada \
  tests/test_ui.py::test_tarjeta_varios_targets_no_inventa_uno_y_none_no_suma_parcial
```

Expected: 5 FAILED: tres `tuple index out of range`, `KeyError: 'fase'` y el grupo nuevo `sint`.

- [ ] **Step 2: Sustituir tuplas por modelos del dominio**

Construir las ubicaciones con `app.pantalla_dinero.FilaUbicacion`, como ya hace el tercer caso, y las campanas con el modelo real correspondiente. No ampliar tuplas posicionales. Mantener `gasta_sin_vender=True`, moneda, clics y venta exactos. Una lectura US fallida debe seguir sin tumbar MX.

- [ ] **Step 3: Resolver `fase` y `sint` por contrato, no por preferencia**

Para Temporada, usar la clave `fase` que devuelve el contrato vigente si debe existir; si fue renombrada, adaptar el consumidor y demostrar que fase `baja`, acciones y conteos siguen presentes. Para la tarjeta, comprobar que `sint` significa entidades sin target y que no inventa meta ni suma datos parciales. Actualizar la lista esperada solo si esa agrupacion es intencional; en caso contrario, eliminar la agrupacion en producto.

- [ ] **Step 4: Repetir y commit**

Run: los comandos de Step 1.

Expected: 5 PASS; `None` nunca se vuelve cero y un fallo de lectura no borra los resultados de otra plataforma.

```bash
git add tests/test_notifica.py tests/test_temporada01_a.py tests/test_ui.py \
  app/notifica_campanas.py app/dashboard_temporada.py app/ui_campanas.py
git commit -m "fix(notificaciones): alinea modelos, fase y agrupacion sin targets"
```

---

### Task 9: Aislar la reversa global de JEV y cerrar las dos invariantes de Ola A1

**Files:**
- Modify: `tests/test_jev_catalogo.py:1039-1071`
- Modify: `tests/test_ola_a1_invariantes.py`
- Modify solo si la prueba JEV comparte el arranque del cluster: `tests/helpers/pg.py`

**Interfaces:**
- Consumes: receta de cluster desechable de `verify/Launch.md:11-18` (`initdb`/`pg_ctl`), reversas 0052/0050/0049 y las invariantes `test_ola_a1_invariantes_en_pg16` y `test_pausador_fabrica_close_cierra_http_y_propia`.
- Produces: reversa de roles en un cluster donde solo existe la base de la prueba, sin depender de privilegios de `app_jev` en otras bases.

- [ ] **Step 1: Reproducir con la base `postgres` migrada**

`verify/Launch.md:30-33` migra las canonicas sobre la base `postgres` del cluster; ahi `0049` crea `app_jev` y sus GRANT (`0049_jev_ads.sql:426-428`) y `0052` suma los suyos (`0052:237-238`). PostgreSQL no permite `DROP ROLE` mientras el rol tenga privilegios en cualquier base del cluster.

1. Cluster nuevo con las canonicas aplicadas sobre `postgres` segun `verify/Launch.md`.
2. JEV solo: Expected FAIL con `DependentObjectsStillExist` al eliminar `app_jev`, aunque no exista ningun template; con la base migrada tampoco se cumple el `PASS` que suponia la version anterior de este paso.
3. Crear despues un template canonico con `db_desde_template` y repetir: el mismo FAIL.

`tests/test_ola_a1_invariantes.py`: Expected 2 FAILED, uno por invariante de esquema/recursos y otro por cierre de `PausadorFabrica`.

- [ ] **Step 2: Correr la reversa en su propio cluster desechable**

`limpiar_templates()` solo borra las DB template creadas por este proceso (`tests/helpers/pg.py:115-125`); no quita los GRANT que `0049` dejo en `postgres`. Arrancar un cluster desechable propio con la receta de `verify/Launch.md:11-18`, resolviendo el bindir con `pg_config --bindir` (en Ubuntu `initdb`/`pg_ctl` viven ahi, no en PATH) y la misma version mayor que el cluster de pruebas: `initdb` sobre un `mktemp -d`, puerto libre y `listen_addresses=127.0.0.1`. Aplicar ahi `ORDEN` y las reversas 0052/0050/0049, y detenerlo y borrarlo al final del caso. La prueba conserva su propia DB y comprueba que las tablas JEV desaparecen y `app_jev` queda ausente. No revocar, borrar ni tocar roles o bases de `postgres` ni de otros clusters, y no usar un glob de nombres. Si falta `initdb` en el bindir, fallar visible con `CI` definida y omitir solo fuera de CI, declarandolo en el informe de Task 10.

- [ ] **Step 3: Repetir JEV y resolver Ola A1 en su entrada real**

Ejecutar JEV en su cluster propio: Expected PASS, con o sin template previo en el cluster compartido.

Para Ola A1, mantener la comprobacion PostgreSQL real de lock bidireccional y `close()` de HTTP/conexion propia. Alinear el fixture con el esquema canonico si falta una relacion; corregir el cierre en `PausadorFabrica` solo si los recursos siguen abiertos despues de invocar el context manager real.

- [ ] **Step 4: Repetir y commit**

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_jev_catalogo.py::test_reversa_deja_la_base_como_0001 \
  tests/test_ola_a1_invariantes.py tests/test_helpers_pg.py
```

Expected: todos PASS, sin objetos dependientes de templates previos.

```bash
git add tests/test_jev_catalogo.py tests/test_ola_a1_invariantes.py tests/helpers/pg.py
git commit -m "test(integracion): aísla reversa JEV y cierre de recursos"
```

---

### Task 10: Verificacion integral de la fase 1 y cierre

**Files:**
- Modify solo si cambian comandos o contratos documentados: `docs/DEPLOY.md`, `verify/Launch.md`, `verify/Doctor.md`
- Modify solo si cambia codigo: `graphify-out/` mediante `graphify update .`, sin incluir churn en el commit

- [ ] **Step 1: Ejecutar toda la suite en PostgreSQL desechable**

Aplicar `verify/Launch.md` con un cluster nuevo, las migraciones canonicas y `CI=1`. Exigir 111 tablas base. Si Task 7 creo `0112_*`, las canonicas pasan de 109 a 110 y su `0112_reversa_*` debe existir (`tools/despliegue/comun.sh:205-208`); el conteo de tablas BASE sigue en 111 salvo que 0112 cree tablas, y el despliegue la aplica por el mismo umbral `>= 0076`. La prueba JEV corre en su propio cluster desechable (Task 9): este entorno con `postgres` migrado ya no la bloquea.

Run:

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  ORBIT_DSN_READ=postgresql://orbit:orbit@127.0.0.1:5433/postgres \
  uv run --frozen --python 3.12 python -m pytest -q -rs
```

Expected: **0 FAILED y 0 SKIPPED**; al menos las 7,681 pruebas de la base. No aceptar skips como cobertura equivalente.

- [ ] **Step 2: Ejecutar `verify/` y las compuertas estaticas**

```bash
uv run --frozen --python 3.12 python -m pytest -q -rs verify/
uv run --frozen --python 3.12 ruff check app tests tools
uv run --frozen --python 3.12 ruff format --check app tests tools
pre-commit run --all-files
```

Expected: todo PASS.

- [ ] **Step 3: Repetir arranque y doctor reales**

```bash
.cursor/skills/verify-orbit/helpers/orbit-verify launch --run-id fase1-corregida
.cursor/skills/verify-orbit/helpers/orbit-verify doctor --run-id fase1-corregida
.cursor/skills/verify-orbit/helpers/orbit-verify cleanup --run-id fase1-corregida
```

Expected: `/health` 200 y `doctor.json` con `ok: true` y `fallos: []`.

- [ ] **Step 4: Revisar limpieza y diff final**

Run: `git status --short`, `git diff --check` y, si cambio codigo, `graphify update .`.

Expected: sin logs, bases, capturas, ambientes temporales ni cambios ajenos. Revisar que ninguna correccion actualizo expectativas sin evidencia escrita en su tarea.

- [ ] **Step 5: Informe de aceptacion**

El informe debe incluir: base, commits por tarea, rojos iniciales y verdes finales, total de la suite, skips, Ruff, pre-commit, migraciones, doctor y cualquier P2 abierto. Fase 1 solo pasa con **cero P0/P1 abiertos y toda la verificacion anterior en verde**. No comenzar Fase 2 hasta registrar ese resultado.
