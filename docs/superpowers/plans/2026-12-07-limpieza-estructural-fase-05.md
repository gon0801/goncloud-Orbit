# Limpieza estructural Fase 5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminar las reexportaciones muertas de `app/cycle.py` y la segunda deteccion redundante de cierres de MeLi sin cambiar decisiones, persistencia, API ni efectos externos.

**Architecture:** `app/cycle.py` conserva su orquestacion y su API publica documentada; los simbolos privados se consumen desde sus modulos duenos. `evaluar_meli_ads` calcula los cierres una vez y reutiliza ese resultado, mientras la entrada efectiva con cierres del ciclo sigue gobernando las aperturas y cooldowns.

**Tech Stack:** Python 3.12, AST de la biblioteca estandar, pytest, PostgreSQL 16 desechable para las pruebas que lo exigen, Ruff, pre-commit, JavaScript/HTML del tablero de auditoria.

**Spec:** `AGENTS.md`, `docs/auditoria-orbit.html` (Fase 5, revision 2) y la evidencia medida incluida en este plan.

## Evidencia de partida

Base exacta: `origin/master @ 6b6fd8e96733ffd614ef9893ba82403070dcca1c`.

- `app/cycle.py:34-135` importa 88 simbolos desde `app.cycle_*`; 70 no se usan en el orquestador y solo se reexportan.
- De esos 70, 53 son privados y 17 publicos. `lee_goals` es el unico de los 70 con llamadores productivos directos: tres. Ademas, el helper de verificacion `.cursor/skills/verify-orbit/helpers/orbit-verify` lo importa de forma perezosa dentro de `_sembrar_productos` (`cmd_launch` lo invoca siempre); tambien debe migrarse. El objetivo medido es eliminar 54 reexportaciones: las 53 privadas y `lee_goals`.
- Se conservan las reexportaciones publicas documentadas: `SinPerfilAplicar`, `pendiente_bid`, `MOTIVO_PRODUCTO_SIN_EVIDENCIA` y las constantes `MOTIVO_*`.
- Once archivos de pruebas consumen los simbolos que se migraran; las referencias privadas que pertenecen realmente a `app/cycle.py`, como `_compromete_tx3`, `_abre_heartbeat` o `_inserta_decisiones`, no cambian.
- En `app/meli_ads/politica.py:919`, la segunda llamada a `detectar_cierres` se ejecuto 9 veces durante 101 evaluaciones instrumentadas y produjo 0 diferencias. Las dos suites dirigidas dieron `80 passed`.

## Global Constraints

- Crear la rama y el worktree desde `origin/master`, nunca desde la copia local atrasada de `master`; no trabajar directamente sobre `master`.
- Antes de Task 1, un modelo distinto al implementador revisa este plan en su propio PR. Maximo 3 rondas; solo un hueco capaz de causar un P0/P1 bloquea.
- Cero cambios de comportamiento: mismas decisiones, notas, propuestas, cierres, motivos, respuestas HTTP y orden del ciclo.
- No tocar migraciones, datos, produccion, Amazon, Mercado Libre ni servicios vecinos. No hay despliegue en este encargo.
- No anadir dependencias ni nuevos modulos, wrappers, dispatchers o contextos para desplazar la complejidad.
- No subir techos ni cambiar `ALLOWLIST_TAMANO` o `ALLOWLIST_TAMANO_TECHO`; este refactor adelgaza archivos y no altera su presupuesto.
- Python 3.12, Ruff `line-length=100`, espanol sin acentos en codigo y comentarios. No borrar pruebas ni relajar expectativas para obtener verde.
- Cada prueba nueva debe fallar primero contra el codigo anterior por la razon prevista y pasar despues del cambio.
- Despues de modificar codigo, ejecutar `graphify update .`; revisar los artefactos generados y no commitear ruido.
- Cada task termina con sus comprobaciones en verde y un commit propio. La revision de codigo la realiza un modelo distinto al implementador.
- La reversa es `git revert` de los commits del PR; no hay estado durable que migrar ni efectos externos que deshacer.

## Matriz de fallos y comprobacion

| Frontera | Nivel de medicion | Respuesta ante fallo | Dependencia apagada o lectura incompleta | Cambio de modo, cierre o reinicio | Prueba de entrada real |
|---|---|---|---|---|---|
| Imports productivos | Por archivo y simbolo | `ImportError` o coleccion roja: detener; no restaurar la fachada como parche | Un llamador omitido se considera fallo de migracion, no compatibilidad opcional | No cambia modos ni reinicios | Importacion y pruebas de `productos_verifica`, `pantalla_decisiones_producto`, `apply_producto` |
| Imports y monkeypatches de pruebas | Por atributo y archivo de test | Un doble que ya no intercepta produce fallo visible: migrar el objetivo al modulo dueno | No sustituir dobles por respuestas vacias ni borrar escenarios | Las pruebas de muerte/reinicio conservan sus entradas | Los 11 archivos de tests listados en Task 1 |
| Evaluacion pura MeLi | Por `Entrada` y `Evaluacion` completa | Si la salida cambia o una dependencia oculta exige la segunda llamada, detener y conservar el codigo anterior | Datos ausentes siguen `None`; no se inventan cierres | La entrada efectiva conserva cooldown y anti-ping-pong del mismo ciclo | `evaluar_meli_ads(entrada)` con una fuga que cierra y una posible inclusion |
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

### Task 2: Detectar los cierres de MeLi una sola vez

**Files:**
- Modify: `app/meli_ads/politica.py:900-925`
- Test: `tests/test_meli_ads_politica.py`
- Test: `tests/test_meli_ads_campanas.py`

**Interfaces:**
- Consumes: `detectar_cierres(entrada: Entrada) -> tuple[Cierre, ...]` y `evaluar_meli_ads(entrada: Entrada) -> Evaluacion`.
- Produces: una sola llamada a `detectar_cierres` por `evaluar_meli_ads`; `Evaluacion` conserva exactamente `propuestas`, `cierres`, `bloqueos`, `motivos`, `fecha_corte`, `modo` y `politica`.

- [ ] **Step 1: Agregar la prueba de una sola deteccion y salida identica**

Agregar `from app.meli_ads import politica` a `tests/test_meli_ads_politica.py` y esta prueba, reutilizando los helpers existentes:

```python
def test_evaluacion_detecta_cierres_una_vez_y_conserva_resultado(monkeypatch):
    abierta = PropuestaAbierta(
        id=21,
        tipo="pausar_fuga_30d",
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
        abiertas=(abierta,),
    )
    esperada = evaluar_meli_ads(entrada)
    original = politica.detectar_cierres
    llamadas = 0

    def cuenta(valor):
        nonlocal llamadas
        llamadas += 1
        return original(valor)

    monkeypatch.setattr(politica, "detectar_cierres", cuenta)
    actual = politica.evaluar_meli_ads(entrada)
    assert actual == esperada
    assert llamadas == 1
```

El escenario ejercita una fuga `aplicada_observada` y el bloqueo anti-ping-pong de una posible inclusion en el mismo ciclo.

- [ ] **Step 2: Ejecutar la prueba contra el codigo anterior**

Run:

```bash
uv run --frozen --python 3.12 python -m pytest -q \
  tests/test_meli_ads_politica.py::test_evaluacion_detecta_cierres_una_vez_y_conserva_resultado
```

Expected: `actual == esperada` pasa y `llamadas == 1` falla con `assert 2 == 1`. Esto demuestra que el rojo mide la duplicacion, no un cambio de negocio.

- [ ] **Step 3: Reutilizar los cierres ya calculados**

En `app/meli_ads/politica.py`, reemplazar:

```python
cierres = detectar_cierres(efectiva) if cierres_del_ciclo else cierres_previos
```

por:

```python
cierres = cierres_previos
```

Mantener intacta `efectiva`: las aperturas siguen usando los cierres del ciclo para cooldown y anti-ping-pong. No extraer otro helper ni crear un dispatcher.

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

Expected: el cambio productivo es de una linea; la prueba conserva salida identica y exige una llamada. No commitear artefactos generados accidentalmente.

- [ ] **Step 6: Commit**

```bash
git add app/meli_ads/politica.py tests/test_meli_ads_politica.py
git commit -m "refactor(meli-ads): detecta cierres una vez por evaluacion"
```

---

### Task 3: Verificar el conjunto y cerrar los dos pendientes del tablero

**Files:**
- Modify: `docs/auditoria-orbit.html` (`RESULTADO_FASE5`, `RESULTADO_FASE6`)
- Test: `tests/test_architecture.py`
- Test: `tests/test_meli_ads_politica.py`
- Test: `tests/test_meli_ads_campanas.py`

**Interfaces:**
- Consumes: los commits verdes de Tasks 1 y 2.
- Produces: Fase 5 revision 3 con 8/8 verificados y Fase 6 revision 3 con el veredicto termo-nuclear actualizado; los hallazgos anteriores permanecen como historial, no como pendientes activos.

- [ ] **Step 1: Ejecutar las compuertas completas sobre el resultado final**

Run:

```bash
uv run --frozen python -m pytest -q
ruff check app tests tools
ruff format --check app tests tools
pre-commit run --all-files
```

Expected: suite completa PASS con 0 FAILED y 0 SKIPPED; Ruff, formato y pre-commit PASS. Un skip de base de datos impide cerrar este task. Cualquier regresion se corrige antes de actualizar el tablero.

- [ ] **Step 2: Marcar las correcciones solo despues del verde**

En `RESULTADO_FASE5`:

```javascript
revision: 3,
correccion: "Reexportaciones muertas eliminadas en cycle.py y deteccion de cierres MeLi reducida a una llamada por evaluacion; comportamiento conservado y suite completa en verde.",
hallazgos: {},
```

Actualizar las evidencias de `Buscar duplicación de helpers y fuentes canónicas` y `Revisar orquestación secuencial innecesaria` con los resultados reales de Tasks 1 y 2. En `RESULTADO_FASE6`, usar `revision: 3` y sustituir el veredicto por:

```text
Pasa la barra thermo-nuclear para los cinco modulos revisados: los dos P2 estructurales fueron corregidos y verificados. No aparecieron P0/P1; la suite completa, Ruff y pre-commit estan en verde. Se conserva como seguimiento previo que no hay CI para la suite completa y las notas de despliegue fuera de alcance.
```

La funcion `aplicarResultadoFase5` ya marca verificado cuando no existe un hallazgo activo y conserva el historial en `t.hallazgos`; no cambiar esa logica.

- [ ] **Step 3: Validar el JavaScript y la migracion del tablero**

Run:

```bash
python3 - <<'PY' | node --check
from pathlib import Path
texto = Path("docs/auditoria-orbit.html").read_text()
print(texto.split("<script>", 1)[1].split("</script>", 1)[0])
PY
```

Despues evaluar el script hasta antes de `cargar();` con `document` y `localStorage` simulados, inicializar `estado = estadoInicial()` y ejecutar `aplicarResultadoFase5()` y `aplicarResultadoFase6()`. Comprobar con aserciones JavaScript:

```javascript
const f5 = estado.fases.find((f) => f.nombre.startsWith("5."));
if (f5.tareas.some((t) => t.estado !== "verificado")) {
  throw new Error("Fase 5 no quedo completamente verificada");
}
if (estado.revisionFase5 !== 3 || estado.revisionFase6 !== 3) {
  throw new Error("Revisiones del tablero incorrectas");
}
```

Repetir desde un estado con `revisionFase5 = 2`, hallazgos y notas manuales: la actualizacion debe marcar verificado sin borrar el historial ni duplicar evidencia.

- [ ] **Step 4: Revisar el entregable final**

Run:

```bash
git status --short
git diff --check
git diff origin/master...HEAD --stat
```

Expected: solo los archivos declarados en Tasks 1-3; ningun log, worktree, base de prueba, plugin temporal ni artefacto accidental. Un modelo distinto al implementador revisa el diff completo antes de integrar.

- [ ] **Step 5: Commit del cierre**

```bash
git add docs/auditoria-orbit.html
git commit -m "docs(auditoria): verifica limpieza estructural de fase 5"
```

No desplegar. La integracion sigue el flujo normal de PR a `master`; cualquier P2 nuevo queda anotado y solo un P0/P1 real impide el merge conforme a `AGENTS.md`.
