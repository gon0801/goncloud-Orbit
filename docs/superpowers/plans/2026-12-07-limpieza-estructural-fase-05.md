# Limpieza estructural Fase 5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminar las reexportaciones muertas de `app/cycle.py` sin cambiar decisiones, persistencia, API ni efectos externos. En MeLi se confirmo que la segunda deteccion de cierres NO es redundante para el borde `mapa=None` (una `incluir_publicacion` abierta del mismo item pasa a `obsoleta` por anti-ping-pong cuando el item cierra `aplicada_observada` en el ciclo); se conserva y se blinda con una prueba de regresion en lugar de eliminarla.

**Architecture:** `app/cycle.py` conserva su orquestacion y su API publica documentada; los simbolos privados se consumen desde sus modulos duenos. `evaluar_meli_ads` conserva sus dos pasadas de `detectar_cierres`: la primera calcula los cierres de la foto y la segunda, sobre la entrada efectiva con esos cierres del ciclo, los reutiliza para gobernar aperturas, cooldowns y anti-ping-pong. La segunda pasada es load-bearing para el borde de mapa ausente y se conserva.

**Tech Stack:** Python 3.12, AST de la biblioteca estandar, pytest, PostgreSQL 16 desechable para las pruebas que lo exigen, Ruff y pre-commit.

**Spec:** `AGENTS.md` y la evidencia medida incluida en este plan. La revision 2 de la auditoria estructural que origino el encargo es un tablero externo no versionado en este repo; este plan no depende de el para ejecutarse.

## Evidencia de partida

Base exacta: `origin/master @ 6b6fd8e96733ffd614ef9893ba82403070dcca1c`.

- `app/cycle.py:34-135` importa 88 simbolos desde `app.cycle_*`; 70 no se usan en el orquestador y solo se reexportan.
- De esos 70, 53 son privados y 17 publicos. `lee_goals` es el unico de los 70 con llamadores productivos directos: tres. Ademas, el helper de verificacion `.cursor/skills/verify-orbit/helpers/orbit-verify` lo importa de forma perezosa dentro de `_sembrar_productos` (`cmd_launch` lo invoca siempre); tambien debe migrarse. El objetivo medido es eliminar 54 reexportaciones: las 53 privadas y `lee_goals`.
- Se conservan las reexportaciones publicas documentadas: `SinPerfilAplicar`, `pendiente_bid`, `MOTIVO_PRODUCTO_SIN_EVIDENCIA` y las constantes `MOTIVO_*`.
- Once archivos de pruebas consumen los simbolos que se migraran; las referencias privadas que pertenecen realmente a `app/cycle.py`, como `_compromete_tx3`, `_abre_heartbeat` o `_inserta_decisiones`, no cambian.
- En `app/meli_ads/politica.py:919`, la segunda llamada a `detectar_cierres` se ejecuto 9 veces durante 101 evaluaciones instrumentadas y produjo 0 diferencias; esa medicion no cubrio el borde `mapa=None`. Medido contra la base: con propuestas abiertas id 21 (`pausar_fuga_30d`, cierra `aplicada_observada` por anuncio `idle`) e id 22 (`incluir_publicacion`) sobre `MLM1`, la primera pasada solo cierra la 21; la segunda pasada, con los cierres del ciclo, cierra la 22 como `obsoleta` (`condicion_ya_no_se_cumple`, via `anti_ping_pong`). La segunda deteccion NO es redundante en ese borde. Las dos suites dirigidas dieron `80 passed`.

## Global Constraints

- Crear la rama y el worktree desde `origin/master`, nunca desde la copia local atrasada de `master`; no trabajar directamente sobre `master`.
- Antes de Task 1, un modelo distinto al implementador revisa este plan en su propio PR. Maximo 3 rondas; solo un hueco capaz de causar un P0/P1 bloquea.
- Cero cambios de comportamiento: mismas decisiones, notas, propuestas, cierres, motivos, respuestas HTTP y orden del ciclo.
- No tocar migraciones, datos, produccion, Amazon, Mercado Libre ni servicios vecinos. No hay despliegue en este encargo.
- No anadir dependencias ni nuevos modulos, wrappers, dispatchers o contextos para desplazar la complejidad.
- No subir techos ni cambiar `ALLOWLIST_TAMANO` o `ALLOWLIST_TAMANO_TECHO`; este refactor adelgaza archivos y no altera su presupuesto.
- Python 3.12, Ruff `line-length=100`, espanol sin acentos en codigo y comentarios. No borrar pruebas ni relajar expectativas para obtener verde.
- Cada prueba nueva debe fallar primero contra el codigo anterior por la razon prevista y pasar despues del cambio. Excepcion Task 2: es un candado de comportamiento que pasa en la base y cuyo rojo se demuestra contra el cambio propuesto (quitar la segunda deteccion), que queda descartado.
- Despues de modificar codigo, ejecutar `graphify update .`; revisar los artefactos generados y no commitear ruido.
- Cada task termina con sus comprobaciones en verde y un commit propio. La revision de codigo la realiza un modelo distinto al implementador.
- La reversa es `git revert` de los commits del PR; no hay estado durable que migrar ni efectos externos que deshacer.

## Matriz de fallos y comprobacion

| Frontera | Nivel de medicion | Respuesta ante fallo | Dependencia apagada o lectura incompleta | Cambio de modo, cierre o reinicio | Prueba de entrada real |
|---|---|---|---|---|---|
| Imports productivos | Por archivo y simbolo | `ImportError` o coleccion roja: detener; no restaurar la fachada como parche | Un llamador omitido se considera fallo de migracion, no compatibilidad opcional | No cambia modos ni reinicios | Importacion y pruebas de `productos_verifica`, `pantalla_decisiones_producto`, `apply_producto` |
| Imports y monkeypatches de pruebas | Por atributo y archivo de test | Un doble que ya no intercepta produce fallo visible: migrar el objetivo al modulo dueno | No sustituir dobles por respuestas vacias ni borrar escenarios | Las pruebas de muerte/reinicio conservan sus entradas | Los 11 archivos de tests listados en Task 1 |
| Evaluacion pura MeLi | Por `Entrada` y `Evaluacion` completa | Si la salida cambia o una dependencia oculta exige la segunda llamada, detener y conservar el codigo anterior | Datos ausentes siguen `None`; no se inventan cierres | La entrada efectiva conserva cooldown y anti-ping-pong del mismo ciclo | `evaluar_meli_ads(entrada)` con fuga id 21 que cierra y `incluir_publicacion` id 22 abierta sobre el mismo item; la 22 debe cerrar `obsoleta` |
| Grafo y artefactos | Por worktree | Un fallo de `graphify update .` se investiga; no se marca verificado sin resolverlo | Archivos preexistentes no se mezclan con el cambio | Repetir la generacion debe dejar solo artefactos intencionales | `git status --short` y diff final |
| Cierre completo | Por commit y suite entera | Cualquier fallo detiene el cierre; no se baja el alcance ni se marcan tareas verificadas | PostgreSQL ausente produce skips visibles y no permite cerrar | La reversa es revertir el PR, sin pasos operativos | `python -m pytest -q`, Ruff y pre-commit |

---

### Task 1: Consumir los simbolos desde sus modulos duenos y podar `cycle.py`

**Files:**
- Modify: `app/cycle.py:9-155`
- Modify: `app/cycle_serializacion.py:25-26`
- Modify: `app/cycle_sombra.py:27-29`
- Modify: `app/productos_verifica.py:38`
- Modify: `app/pantalla_decisiones_producto.py:39`
- Modify: `app/apply_producto.py:86`
- Modify: `.cursor/skills/verify-orbit/helpers/orbit-verify:423`
- Test: `tests/test_architecture.py`
- Test: `tests/test_apply_cola.py`
- Test: `tests/test_apply_producto.py`
- Test: `tests/test_cycle.py`
- Test: `tests/test_cycle_apply.py`
- Test: `tests/test_cycle_pause_cooldown.py`
- Test: `tests/test_cycle_target_ciclo.py`
- Test: `tests/test_optimizer_goals.py`
- Test: `tests/test_orbit07_m5m6.py`
- Test: `tests/test_productos_io.py`
- Test: `tests/test_productos_pausa.py`
- Test: `tests/test_temporada01_d.py`

**Interfaces:**
- Consumes: las funciones y clases ya existentes en `app.cycle_apply`, `app.cycle_grupos`, `app.cycle_recorrido`, `app.cycle_serializacion`, `app.cycle_sombra`, `app.cycle_target` y `app.cycle_temporada`; sus firmas y retornos no cambian.
- Produces: `app.cycle` conserva `corre_ciclo`, `atender_plataforma`, `reproduce`, `job_key_de`, `motivo_de_salto`, `CicloOcupado`, `ApplyAbortado`, `SinPerfilAplicar`, `ResultadoCiclo`, `ResultadoAtencion`, `MOTIVO_*` y `pendiente_bid`; `lee_goals` se importa desde `app.cycle_grupos`.

- [ ] **Step 1: Agregar el candado de arquitectura que falla contra la base**

Agregar en `tests/test_architecture.py`:

```python
def test_cycle_no_reexporta_simbolos_fuera_de_su_api_publica():
    ruta = APP / "cycle.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    usados = {nodo.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Name)}
    publicos = {"SinPerfilAplicar", "pendiente_bid", "MOTIVO_PRODUCTO_SIN_EVIDENCIA"}
    sobrantes: list[str] = []
    for nodo in arbol.body:
        if not isinstance(nodo, ast.ImportFrom):
            continue
        if not nodo.module or not nodo.module.startswith("app.cycle_"):
            continue
        for alias in nodo.names:
            nombre = alias.asname or alias.name
            es_publico = nombre.startswith("MOTIVO_") or nombre in publicos
            if nombre not in usados and not es_publico:
                sobrantes.append(f"{nodo.module}.{nombre}")
    assert not sobrantes, (
        "cycle.py debe importar privados solo cuando los usa; los demas se "
        f"consumen desde su modulo dueno: {sorted(sobrantes)}"
    )
```

Este candado permite las constantes y excepciones publicas documentadas, pero no `lee_goals` ni ningun privado sin uso local.

- [ ] **Step 2: Ejecutar el candado y conservar el rojo**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_architecture.py::test_cycle_no_reexporta_simbolos_fuera_de_su_api_publica
```

Expected: FAIL con 54 nombres: 53 privados y `app.cycle_grupos.lee_goals`. No cambiar el candado para reducir esa lista.

- [ ] **Step 3: Migrar `lee_goals` en produccion y pruebas**

En `app/productos_verifica.py`, `app/pantalla_decisiones_producto.py`, `app/apply_producto.py`, `.cursor/skills/verify-orbit/helpers/orbit-verify` (`_sembrar_productos`, import perezoso que `cmd_launch` invoca siempre), `tests/test_apply_producto.py`, `tests/test_productos_io.py` y `tests/test_productos_pausa.py`, reemplazar:

```python
from app.cycle import lee_goals
```

por:

```python
from app.cycle_grupos import lee_goals
```

No cambiar la funcion, sus argumentos ni sus resultados.

- [ ] **Step 4: Migrar los accesos privados de las pruebas**

Importar el modulo dueno en cada archivo y reemplazar solamente estos accesos:

| Archivo de prueba | Reemplazo exacto |
|---|---|
| `tests/test_apply_cola.py` | `cycle._mezcla_evidencias_persistidas` -> `cycle_apply._mezcla_evidencias_persistidas` |
| `tests/test_apply_producto.py` | `ciclo._ProductosCiclo` y `ciclo._pendientes_pausa_producto` -> `cycle_sombra._ProductosCiclo` y `cycle_sombra._pendientes_pausa_producto` |
| `tests/test_cycle.py` | `cycle._mezcla_evidencias_persistidas` -> `cycle_apply._mezcla_evidencias_persistidas`; `ciclo._goal_json` -> `cycle_serializacion._goal_json`; `ciclo._procesa_decisora` -> `cycle_recorrido._procesa_decisora`; `ciclo._FamiliasCiclo` -> `cycle_target._FamiliasCiclo` |
| `tests/test_cycle_apply.py` | `ciclo._aplicador_real` -> `cycle_apply._aplicador_real` |
| `tests/test_cycle_pause_cooldown.py` | `cycle._procesa_decisora` -> `cycle_recorrido._procesa_decisora`; `cycle._FamiliasCiclo` -> `cycle_target._FamiliasCiclo` |
| `tests/test_cycle_target_ciclo.py` | `ciclo._lee_familias_ciclo` -> `cycle_target._lee_familias_ciclo` |
| `tests/test_optimizer_goals.py` | `cycle._ProductosCiclo` y `cycle._meta_viva` -> `cycle_sombra._ProductosCiclo` y `cycle_sombra._meta_viva` |
| `tests/test_orbit07_m5m6.py` | `ciclo._procesa_decisora` -> `cycle_recorrido._procesa_decisora`; `ciclo._FamiliasCiclo` -> `cycle_target._FamiliasCiclo` |
| `tests/test_temporada01_d.py` | `ciclo._procesa_grupo` -> `cycle_grupos._procesa_grupo`; `ciclo._FamiliasCiclo` -> `cycle_target._FamiliasCiclo`; `ciclo._anota_regreso_retenido` y `ciclo._frontera_temporada` -> `cycle_temporada._anota_regreso_retenido` y `cycle_temporada._frontera_temporada` |

Usar imports de modulo acordes con el estilo de cada archivo, por ejemplo:

```python
from app import cycle_apply, cycle_recorrido, cycle_serializacion, cycle_target
```

No migrar `_fase_notifica`, `_fase_apply`, `_fase_reconciliacion`, `_guard_apply` ni helpers definidos en `app/cycle.py`: `cycle.py` si los utiliza y sus importaciones permanecen.

- [ ] **Step 5: Corregir los tipos y podar las importaciones muertas**

En `app/cycle_serializacion.py` y `app/cycle_sombra.py`, cambiar dentro de `TYPE_CHECKING`:

```python
from app.cycle_grupos import _Contadores
```

Eliminar de `app/cycle.py` los 53 nombres privados sin uso y `lee_goals`. Conservar los privados que el orquestador si ejecuta y las reexportaciones publicas permitidas por el candado. Quitar `lee_goals` de la lista del docstring y cambiar los comentarios de importacion a `re-export publico` donde ese sea su unico proposito. No modificar `ALLOWLIST_TAMANO` ni sus techos.

- [ ] **Step 6: Ejecutar el candado y todas las entradas migradas**

Comprobar primero las tres importaciones productivas reales; `productos_verifica` y `pantalla_decisiones_producto` no tienen un archivo de prueba dedicado en esta base:

```bash
uv run --frozen --python 3.12 python -c \
  "import app.productos_verifica; import app.pantalla_decisiones_producto; import app.apply_producto"
```

Expected: proceso termina con codigo 0 y sin `ImportError`.

Comprobar que no queda ningun llamador de `lee_goals` por `app.cycle` (el helper `orbit-verify` importa el simbolo de forma perezosa y las pruebas no lo ejercitan, por lo que ninguna otra compuerta lo detecta):

```bash
git grep -n 'from app.cycle import lee_goals' -- . ':!docs'
```

Expected: sin coincidencias (git grep devuelve codigo 1). Si aparece alguna ruta, migrarla a `from app.cycle_grupos import lee_goals`; no restaurar la reexportacion.

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_architecture.py \
  tests/test_apply_cola.py tests/test_apply_producto.py tests/test_cycle.py \
  tests/test_cycle_apply.py tests/test_cycle_pause_cooldown.py \
  tests/test_cycle_target_ciclo.py tests/test_optimizer_goals.py \
  tests/test_orbit07_m5m6.py tests/test_productos_io.py \
  tests/test_productos_pausa.py tests/test_temporada01_d.py
```

Expected: PASS, 0 FAILED y 0 SKIPPED con PostgreSQL disponible. Si falla una importacion o un monkeypatch, corregir el llamador concreto; no restaurar reexportaciones para obtener verde.

- [ ] **Step 7: Actualizar el grafo y revisar el diff**

Run:

```bash
graphify update .
git status --short
git diff --check
```

Expected: sin errores de whitespace. Excluir del commit los artefactos de `graphify-out/` que no representen una actualizacion intencional; el diff de codigo solo contiene imports, docstrings y el nuevo candado.

- [ ] **Step 8: Commit**

```bash
git add app/cycle.py app/cycle_serializacion.py app/cycle_sombra.py \
  app/productos_verifica.py app/pantalla_decisiones_producto.py app/apply_producto.py \
  .cursor/skills/verify-orbit/helpers/orbit-verify \
  tests/test_architecture.py tests/test_apply_cola.py tests/test_apply_producto.py \
  tests/test_cycle.py tests/test_cycle_apply.py tests/test_cycle_pause_cooldown.py \
  tests/test_cycle_target_ciclo.py tests/test_optimizer_goals.py \
  tests/test_orbit07_m5m6.py tests/test_productos_io.py \
  tests/test_productos_pausa.py tests/test_temporada01_d.py
git commit -m "refactor(cycle): consume helpers desde sus modulos duenos"
```

---

### Task 2: Confirmar y blindar la segunda deteccion de cierres de MeLi

**Files:**
- Test: `tests/test_meli_ads_politica.py`

**Interfaces:**
- Consumes: `detectar_cierres(entrada: Entrada) -> tuple[Cierre, ...]` y `evaluar_meli_ads(entrada: Entrada) -> Evaluacion`.
- Produces: `evaluar_meli_ads` sin cambios; una prueba de regresion que fija que la segunda pasada cierra la `incluir_publicacion` del mismo item como `obsoleta` cuando un cierre del ciclo la vuelve `anti_ping_pong`.

- [ ] **Step 1: Agregar la prueba de regresion con cierres concretos**

Agregar `from app.meli_ads import politica` a `tests/test_meli_ads_politica.py` y esta prueba, reutilizando los helpers existentes. Fija los cierres que da hoy la base en lugar de compararlos contra otra corrida del mismo codigo:

```python
def test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong(monkeypatch):
    fuga = PropuestaAbierta(
        id=21,
        tipo="pausar_fuga_30d",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    inclusion = PropuestaAbierta(
        id=22,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    anuncio = _anuncio(
        "MLM1",
        ad_status="idle",
        catalogo_estado="active",
        stock=20,
        dias=_dias(cost="0", ventas="0"),
    )
    entrada = _entrada(
        campanas=(_campana(),),
        anuncios=(anuncio,),
        margenes={"MLM1": Decimal("30")},
        ordenes_90d={"MLM1": 3},
        abiertas=(fuga, inclusion),
    )
    original = politica.detectar_cierres
    llamadas = 0

    def cuenta(valor):
        nonlocal llamadas
        llamadas += 1
        return original(valor)

    monkeypatch.setattr(politica, "detectar_cierres", cuenta)
    evaluacion = politica.evaluar_meli_ads(entrada)
    cierres = {(c.propuesta_id, c.estado, c.cierre_motivo) for c in evaluacion.cierres}
    assert cierres == {
        (21, "aplicada_observada", "anuncio_retirado"),
        (22, "obsoleta", "condicion_ya_no_se_cumple"),
    }
    assert llamadas == 2
```

El escenario ejercita una fuga `aplicada_observada` (id 21; `idle` es estado retirado) y una `incluir_publicacion` abierta del mismo item (id 22). En la primera pasada la 22 sigue abierta; en la segunda, con el cierre del ciclo de la 21, `_vencida` devuelve `anti_ping_pong` y la 22 cierra como `obsoleta`. Los valores esperados son literales medidos contra la base `origin/master`, no se calculan con el codigo bajo prueba.

- [ ] **Step 2: Ejecutar la prueba contra la base y contra el cambio propuesto**

Run contra la base (debe pasar: es un candado de comportamiento):

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_meli_ads_politica.py::test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong
```

Expected: PASS, `llamadas == 2` y la 22 `obsoleta`.

Para demostrar que la prueba mide la dependencia, aplicar temporalmente la edicion del Step 3 (`cierres = cierres_previos`) y volver a correrla:

Expected: FAIL; `llamadas` queda en 1 y el conjunto de cierres pierde `(22, "obsoleta", ...)`, con la 22 abierta. Revertir esa edicion. Esto demuestra que eliminar la segunda llamada cambia el comportamiento y la regla de la matriz manda conservarla.

- [ ] **Step 3: Conservar la segunda deteccion (no eliminar la llamada)**

No modificar `app/meli_ads/politica.py`. Se conserva:

```python
cierres = detectar_cierres(efectiva) if cierres_del_ciclo else cierres_previos
```

La segunda pasada es load-bearing para el borde `mapa=None` con una `incluir_publicacion` abierta del mismo item que cierra `aplicada_observada` en el ciclo: la cierra como `obsoleta` (`anti_ping_pong`), tal como agrego `a09beb3a` a proposito. Con `cierres = cierres_previos` esa inclusion quedaria abierta y se rompe el anti-ping-pong del mismo ciclo. No extraer helpers ni dispatchers.

- [ ] **Step 4: Ejecutar la nueva prueba y las dos suites MeLi**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_meli_ads_politica.py tests/test_meli_ads_campanas.py
```

Expected: PASS, 0 FAILED y 0 SKIPPED con PostgreSQL disponible. En la base medida, las 80 pruebas anteriores mas la nueva deben dar 81 pruebas en verde.

- [ ] **Step 5: Actualizar el grafo y revisar el diff**

Run:

```bash
graphify update .
git status --short
git diff --check
```

Expected: el unico cambio de codigo de este task es la prueba; `app/meli_ads/politica.py` no se toca. No commitear artefactos generados accidentalmente.

- [ ] **Step 6: Commit**

```bash
git add tests/test_meli_ads_politica.py
git commit -m "test(meli-ads): blinda la segunda deteccion de cierres"
```

---

### Task 3: Verificar el conjunto y registrar el cierre

**Files:**
- Modify: `docs/superpowers/plans/2026-12-07-limpieza-estructural-fase-05.md` (seccion `## Cierre de ejecucion`)
- Test: `tests/test_architecture.py`
- Test: `tests/test_meli_ads_politica.py`
- Test: `tests/test_meli_ads_campanas.py`

**Interfaces:**
- Consumes: los commits verdes de Tasks 1 y 2.
- Produces: la seccion `## Cierre de ejecucion` en este plan con las compuertas reales y el veredicto de Fase 5. No hay tablero HTML versionado en este repo; el cierre vive en el plan y en la descripcion del PR de implementacion.

- [ ] **Step 1: Ejecutar las compuertas completas sobre el resultado final**

Run:

```bash
uv run --frozen python -m pytest -q
ruff check app tests tools
ruff format --check app tests tools
pre-commit run --all-files
```

Expected: suite completa PASS con 0 FAILED y 0 SKIPPED; Ruff, formato y pre-commit PASS. Un skip de base de datos impide cerrar este task. Cualquier regresion se corrige antes de registrar el cierre.

- [ ] **Step 2: Registrar el cierre en el plan con los resultados reales**

Anexar al final de este mismo plan la seccion `## Cierre de ejecucion`, solo despues del verde de Step 1, con los resultados medidos. Plantilla:

```markdown
## Cierre de ejecucion

- Task 1: candado de reexportaciones en verde; 54 reexportaciones eliminadas y llamadores (incluido `.cursor/skills/verify-orbit/helpers/orbit-verify`) migrados.
- Task 2: segunda deteccion de cierres de MeLi confirmada load-bearing en el borde `mapa=None` y conservada; `test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong` en verde.
- Compuertas: `python -m pytest -q`, `ruff check`, `ruff format --check` y `pre-commit run --all-files` en verde, sin skips.
- Veredicto Fase 5: reexportaciones muertas eliminadas en cycle.py; la doble deteccion de cierres MeLi se reviso y se conservo por ser load-bearing en el borde `mapa=None`, con prueba de regresion; comportamiento conservado.
```

No inventar un tablero HTML ni tocar archivos fuera de este repo; el cierre queda en este plan y en la descripcion del PR de implementacion.

- [ ] **Step 3: Revisar el entregable final**

Run:

```bash
git status --short
git diff --check
git diff origin/master...HEAD --stat
```

Expected: solo los archivos declarados en Tasks 1-3; ningun log, worktree, base de prueba, plugin temporal ni artefacto accidental. Un modelo distinto al implementador revisa el diff completo antes de integrar.

- [ ] **Step 4: Commit del cierre**

```bash
git add docs/superpowers/plans/2026-12-07-limpieza-estructural-fase-05.md
git commit -m "docs(plan): registra el cierre de la limpieza estructural fase 5"
```

No desplegar. La integracion sigue el flujo normal de PR a `master`; cualquier P2 nuevo queda anotado y solo un P0/P1 real impide el merge conforme a `AGENTS.md`.

## Cierre de ejecucion

- Task 1: candado de reexportaciones en verde; 54 reexportaciones eliminadas (53 privadas y `lee_goals`) y llamadores migrados, incluido `.cursor/skills/verify-orbit/helpers/orbit-verify`. Con `app/cycle.py` de la base el candado falla con esos 54 nombres; en el HEAD `17f7bf77` pasa con 0 sobrantes y `git grep 'from app.cycle import lee_goals'` queda vacio.
- Task 2: segunda deteccion de cierres de MeLi confirmada load-bearing en el borde `mapa=None` y conservada; `test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong` en verde (falla con `cierres = cierres_previos` y vuelve a pasar al revertir). Suites MeLi: 81 passed.
- Compuertas sobre `17f7bf77`: `python -m pytest -q -rs` -> `7685 passed, 1 warning in 1243.91s (0:20:43)`, 0 FAILED y 0 SKIPPED con PostgreSQL 16 desechable (109 migraciones canonicas, 111 tablas base); `ruff check` y `ruff format --check` en verde; `pre-commit run --all-files` (gitleaks y conflictos) en verde.
- Veredicto Fase 5: reexportaciones muertas eliminadas en `app/cycle.py`; la doble deteccion de cierres MeLi se reviso y se conservo por ser load-bearing en el borde `mapa=None`, con prueba de regresion; comportamiento conservado.
- Evidencia detallada medida: [`docs/evidencia/limpieza-estructural-fase-05/cierre.md`](../../evidencia/limpieza-estructural-fase-05/cierre.md).
- Alcance: cero despliegue, cero escrituras externas y cero cambios a `ALLOWLIST_TAMANO` / `ALLOWLIST_TAMANO_TECHO`. `docs/auditoria-orbit.html` es externo al repo y no existe en la maquina de verificacion; no se creo ni modifico.
