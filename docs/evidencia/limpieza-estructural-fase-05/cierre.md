# Cierre de limpieza estructural Fase 5

Verificación del conjunto de la Fase 5 (plan aprobado en
`docs/superpowers/plans/2026-12-07-limpieza-estructural-fase-05.md`) sobre el
commit final de `master`. Este documento registra resultados medidos, no
estimaciones.

## Identidad

- Base del plan: `6b6fd8e96733ffd614ef9893ba82403070dcca1c`.
- HEAD verificado: `17f7bf77397dff07b5e5143ec242d371fa127138`.
- `origin/master` en el momento de la verificación: `17f7bf77397dff07b5e5143ec242d371fa127138`.
- Fecha de verificación: 2026-12-08 UTC (2026-12-07 en America/Los_Angeles).

## PRs y commits integrados

| PR | Tarea | Commit de merge |
|---|---|---|
| #883 | Plan de Fase 5 (revisado y aprobado, sin código) | `ebfc0be8bd861efe6b3840a2a346c789834933f9` |
| #884 | Task 2: cierres MeLi, segunda detección blindada | `9c5dc973c3049b3d6325575f2a2137ba3818e455` (`b83bc4ee00f5ebb42fe7e9fac8498f3d6a2e9779`) |
| #885 | Task 1: poda de `app/cycle.py` y migración de llamadores | `17f7bf77397dff07b5e5143ec242d371fa127138` (`30ffe71acb4ce94a712a8d640b40af68442086ef`) |

## Entorno de verificación

- PostgreSQL 16.15 desechable en WSL, puerto `55456`, rol `orbit` superusuario
  con password `orbit`; autenticación local `trust` como en `verify/Launch.md`.
- 109 migraciones canónicas aplicadas sobre `postgres` (se excluyen `0011_*` y
  `*_reversa_*`, igual que en CI y en `verify/Launch.md`).
- 111 tablas base confirmadas con
  `information_schema.tables` y `table_type='BASE TABLE'`.
- Copia limpia del commit en `/tmp/orbit-f5` (con `.git` nativo de Linux) para
  que `test_despliegue_motor.py` resuelva sus operaciones de git.
- DSN canónico con password:
  `postgresql://orbit:orbit@127.0.0.1:55456/postgres` (también en
  `ORBIT_DSN_READ`).

## Task 1: poda de reexportaciones de `app/cycle.py`

Evidencia rojo -> verde medida en esta verificación:

- Con `app/cycle.py` de la base `6b6fd8e` y el candado actual:
  `1 failed`; el candado reporta **54** nombres sobrantes, entre ellos
  `app.cycle_grupos.lee_goals`.
- Con `app/cycle.py` del HEAD `17f7bf7`: `1 passed`.
- Conteo independiente por AST sobre el HEAD: **0** reexportaciones sobrantes.
- `git grep -n 'from app.cycle import lee_goals' -- . ':!docs'`: sin
  coincidencias (código de salida 1). `lee_goals` se consume desde
  `app.cycle_grupos`, incluido `.cursor/skills/verify-orbit/helpers/orbit-verify`.
- Importaciones productivas reales:
  `python -c 'import app.productos_verifica; import app.pantalla_decisiones_producto; import app.apply_producto'`
  termina con código 0.

Se conservan las reexportaciones públicas documentadas (`SinPerfilAplicar`,
`pendiente_bid`, `MOTIVO_PRODUCTO_SIN_EVIDENCIA` y constantes `MOTIVO_*`).

## Task 2: segunda detección de cierres de MeLi

La segunda pasada de `detectar_cierres` se conservó porque es load-bearing en
el borde `mapa=None` con una `incluir_publicacion` abierta del mismo item que
cierra `aplicada_observada` en el ciclo. Evidencia rojo -> verde reproducida en
esta verificación:

- Base del código: `test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong`
  -> `1 passed`.
- Con el cambio propuesto `cierres = cierres_previos` (eliminar la segunda
  detección): `1 failed`; el conjunto de cierres pierde
  `(22, 'obsoleta', 'condicion_ya_no_se_cumple')` y la inclusión queda abierta.
- Revertido el cambio: `1 passed`.
- Suites MeLi dirigidas:
  `tests/test_meli_ads_politica.py tests/test_meli_ads_campanas.py`
  -> **81 passed** (80 previas + la nueva), 0 failed, 0 skipped.

`app/meli_ads/politica.py` no se modificó en la Fase 5.

## Suite completa

Comando ejecutado desde `/tmp/orbit-f5` (copia limpia del HEAD):

```bash
CI=1 \
ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:55456/postgres \
ORBIT_DSN_READ=postgresql://orbit:orbit@127.0.0.1:55456/postgres \
/tmp/orbit-venv/bin/python -m pytest -q -rs
```

Salida final exacta:

```text
7685 passed, 1 warning in 1243.91s (0:20:43)
```

- **0 failed**, **0 skipped**, código de salida 0.
- 7685 pruebas recolectadas y en verde (>= 7683 exigidas).
- El único warning es `StarletteDeprecationWarning` de `fastapi.testclient`
  por `httpx`; no es un fallo ni un skip.

## Compuertas adicionales

- `ruff check app tests tools` -> `All checks passed!`
- `ruff format --check app tests tools` -> `654 files already formatted`
- `pre-commit run --all-files` (pre-commit 4.7.0, Windows) ->
  `Detect hardcoded secrets ... Passed` y `check for merge conflicts ... Passed`.
- `git grep -n 'from app.cycle import lee_goals' -- . ':!docs'` -> vacío (rc 1).
- `python -c 'import app.productos_verifica; import app.pantalla_decisiones_producto; import app.apply_producto'` -> rc 0.

Nota de entorno: la sesión de Windows tenía `OPENCODE_CONFIG_CONTENT` con
36,334 caracteres, por encima del límite de entorno de Windows que rompía el
arranque de los hooks; se ejecutó pre-commit con esa variable vacía. No afecta
al contenido verificado.

## Nota P2 (preexistente, fuera del alcance de Fase 5)

Las pruebas de `tests/test_promociones01_*` y los helpers de siembra tienen
dependencia de la hora UTC del arranque, ajena a esta Fase:

- Durante 00:00-01:59 UTC, `validado_en = observada_en - 1h` cae en el día UTC
  anterior y los CHECK de `estimacion_escenario` rechazan la siembra
  (`validacion de costo N no es del dia UTC de valoracion`).
- Con `AHORA` de módulo importado a las 23:xx UTC, `AHORA - 47h` cae en la hora
  00:xx UTC y dispara el mismo CHECK.
- Una suite de más de ~60 minutos hace que el texto relativo «Leído hace 2
  hora» cambie a 3 horas.

La suite completa en verde se ejecutó en la ventana segura (arranque 02:04 UTC,
20:43 de duración). Ninguno de estos archivos forma parte del diff de Fase 5;
se anota como P2 de seguimiento y no frena la integración conforme a
`AGENTS.md`.

## Confirmaciones de alcance

- **Cero despliegue**: no se ejecutó `tools/despliegue/desplegar.sh`,
  `checklist.sh` ni ningún paso sobre `goncloud` o servicios vecinos.
- **Cero escrituras externas**: no hubo llamadas de escritura a Amazon, Mercado
  Libre, Odoo ni a producción; toda la verificación usó PostgreSQL desechable
  local y copias en `/tmp`.
- **Cero cambios a `ALLOWLIST_TAMANO` / `ALLOWLIST_TAMANO_TECHO`**: el diff de
  Fase 5 no toca esas constantes; `tests/test_architecture.py` solo agrega el
  candado de reexportaciones.
- El cluster PostgreSQL temporal, las copias `/tmp/orbit-f5*` y las bases de
  prueba se eliminaron al terminar.

## Textos para el tablero externo

`docs/auditoria-orbit.html` es un archivo **externo al repositorio** y **no
existe en esta máquina**. Los textos siguientes están listos para pegarse a
mano en ese tablero; no se creó, modificó ni versionó ningún HTML.

### Fase 5 — revisión 3 (cierre)

```text
Fase 5 — Limpieza estructural (revisión 3, cierre)
Estado: COMPLETA Y VERIFICADA
Base: 6b6fd8e96733ffd614ef9893ba82403070dcca1c
HEAD verificado: 17f7bf77397dff07b5e5143ec242d371fa127138

Alcance ejecutado (plan aprobado en ebfc0be8, PRs #883, #884 y #885):
- Task 1: se eliminaron las 54 reexportaciones muertas de app/cycle.py
  (53 privadas y lee_goals) y se migraron todos sus llamadores, incluido
  .cursor/skills/verify-orbit/helpers/orbit-verify. Candado en verde: 0
  sobrantes; con el cycle.py de la base el mismo candado falla con 54 nombres.
  git grep de "from app.cycle import lee_goals" queda vacío.
- Task 2: la segunda detección de cierres de MeLi NO es redundante en el borde
  mapa=None; se conservó. Prueba de regresión
  test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong: pasa en la base,
  falla si se usa cierres = cierres_previos (pierde la 22 como obsoleta por
  anti_ping_pong) y vuelve a pasar al revertir. Suites MeLi: 81 passed.

Compuertas (HEAD 17f7bf7):
- Suite completa: 7685 passed, 0 failed, 0 skipped (1243.91 s).
- ruff check: All checks passed. ruff format --check: 654 files already
  formatted. pre-commit: gitleaks y conflictos en verde.
- PostgreSQL 16 desechable: 109 migraciones canónicas, 111 tablas base.
- Cero despliegue, cero escrituras externas, cero cambios a ALLOWLIST_TAMANO.

Veredicto: comportamiento conservado; reexportaciones muertas eliminadas; la
doble detección MeLi se revisó, se conservó por ser load-bearing y quedó
sellada con prueba de regresión.
```

### Fase 6 — revisión 3

```text
Fase 6 — revisión 3
Estado: SIN DEFINIR EN EL PLAN APROBADO
Referencia: plan aprobado en ebfc0be8
(docs/superpowers/plans/2026-12-07-limpieza-estructural-fase-05.md).

El plan aprobado en ebfc0be8 cubre únicamente la Fase 5 (Tasks 1-3). No existe
en el repositorio alcance, tarea ni criterio de aceptación de Fase 6, y esta
verificación no inventa ninguno. No se marca trabajo de Fase 6 como hecho.
Esta revisión 3 no cambia el alcance respecto de la revisión 2: Fase 6 queda
pendiente de un plan aprobado.

Nota: docs/auditoria-orbit.html es externo al repositorio y no existe en la
máquina de verificación; estos textos se preparan para pegarse a mano.
```
