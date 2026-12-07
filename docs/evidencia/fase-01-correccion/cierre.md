# Cierre de Fase 1 - Verificacion integral

Informe de aceptacion de la Fase 1 de correccion. Fase 1 solo pasa con **cero P0/P1
abiertos** y toda la verificacion de este documento en verde.

## Base y cabeza verificada

| Concepto | Valor |
|---|---|
| Base exacta | `aed44bdce1dac362c6987a7c9677aa58b0763cce` (`origin/master` al iniciar el plan) |
| HEAD verificado | `0613620170441fb68617bca62c10efc5683cdd9b` (`origin/master` tras integrar la Fase 1) |
| Entorno | WSL, copia limpia `/tmp/orbit-t10` en el HEAD exacto, PostgreSQL 16.15 desechable en `127.0.0.1:55455` |
| Escrituras externas | Ninguna. Cero escrituras a produccion, Amazon, Mercado Libre ni servicios vecinos |
| Despliegue | Ninguno. No se ejecuto `tools/despliegue/desplegar.sh` contra ningun servidor ni se hizo merge |

## PRs y commits por tarea

Los PRs base de la Fase 1 se integraron en este orden. Los rojos iniciales del
inventario suman exactamente **85**.

| PR | Tareas | Commits | Rojos iniciales | Verdes finales |
|---|---|---|---|---|
| #876 | Plan (Fase 0, solo docs) | `a46b5aa1` | 0 (plan revisado antes de codigo) | Plan aprobado; sin codigo |
| #877 | Task 6 y Task 7 | `ff856535`, `e98ea009` | 9 (T6 4 + T7 5) | T6 `4 passed`; T7 `8 passed`; conjuntos `127 passed` / `130 passed` |
| #878 | Task 8 y Task 9 | `5e6c974c`, `80ac9ef8` | 8 (T8 5 + T9 3) | T8 `191 passed`; T9 `12 passed` |
| #879 | Task 3, Task 4 y Task 5 | `09d348c8`, `2d2db136`, `224766e1` | 14 (3 + 2 + 9) | T3 `9 passed`; T4 `2 passed` (`15 passed` de archivo); T5 `37 passed` |
| #880 | Task 1 y Task 2 | `850d13e3`, `46f846bf` | 54 (T1 11 + T2 43) | T1 `58 passed`; T2 `203 passed` (`276 passed` con `test_apply_harvest.py`) |

Conteo del inventario por tarea, tal como lo midio el plan:
**T1 11, T2 43, T3 3, T4 2, T5 9, T6 4, T7 5, T8 5, T9 3 = 85**.

Nota de fidelidad sobre Task 6: el plan esperaba 4 rojos; la reproduccion sobre
`a46b5aa1` mostro `3 failed, 1 passed` porque `test_meli_faltan_es_falla` ya pasaba
en esa base (su fixture esta anclado al mediodia del servidor). El fallo restante se
conservo sin cambios y el inventario de 85 no se altera.

## Suite completa

Entorno: PostgreSQL 16.15 desechable (`postgres:16`, `127.0.0.1:55455`), 109
migraciones canonicas aplicadas sobre la base `postgres`, **111 tablas base**, y
`CI=1`. Sin `-x`, para que cualquier fallo se viera completo.

```bash
CI=1 ORBIT_TEST_DSN=postgresql://orbit:orbit@127.0.0.1:55455/postgres \
  ORBIT_DSN_READ=postgresql://orbit:orbit@127.0.0.1:55455/postgres \
  /tmp/orbit-venv/bin/python -m pytest -q -rs
```

Salida exacta (inicio `2026-12-07 06:12:54 UTC`, fin `2026-12-07 06:35:49 UTC`):

```text
7681 passed, 1 warning in 1372.78s (0:22:52)
```

- `passed`: **7681** (por encima de las 7,681 de la base; el plan exigia al menos esa cifra).
- `failed`: **0**.
- `skipped`: **0**.
- El unico aviso es `StarletteDeprecationWarning` de `fastapi.testclient` sobre `httpx`;
  no es una omision de cobertura.

Nota de entorno (transparencia, Regla 9): el primer intento se lanzo con
`ORBIT_TEST_DSN=postgresql://orbit@127.0.0.1:55455/postgres` (sin password) y dio
`2 failed, 7679 passed, 0 skipped`. Los dos fallos eran
`tests/test_fase2_integridad.py::test_db_connect_registra_password_incluso_en_exito` y
`tests/test_impulso_io.py::test_r09r5_b1a_conexion_propia_lleva_credencial`, ambos
porque exigen password en el DSN. Con el DSN canonico de `verify/Launch.md`
(`orbit:orbit@`) esos dos casos pasan en `1.51s` y la corrida completa queda en
`7681 passed, 0 failed, 0 skipped`. No hubo defecto de producto ni skip.

## Compuertas de verificacion y estaticas

```text
$ /tmp/orbit-venv/bin/python -m pytest -q -rs verify/
20 passed in 1.06s

$ uv run --frozen --python 3.12 ruff check app tests tools
All checks passed!

$ uv run --frozen --python 3.12 ruff format --check app tests tools
654 files already formatted

$ uvx pre-commit run --all-files
Detect hardcoded secrets.................................................Passed
check for merge conflicts................................................Passed
```

`verify/` corrio con el mismo PostgreSQL 16 desechable y `ORBIT_TEST_DSN` canonico.

## Migraciones canonicas y esquema

- Migraciones SQL totales: 174.
- Reversas: 64.
- Parche de datos `0011_*` excluido de la cadena vacia: 1.
- **Canonicas aplicadas: 109** (`174 - 64 - 1`), en orden, con `ON_ERROR_STOP=1`.
- **Tablas base en `information_schema` (`table_schema='public'`, `table_type='BASE TABLE'`): 111**.
- No hubo migracion `0112_*`: Task 7 no necesito tocar SQL, asi que las canonicas
  siguen en 109 y el conteo de tablas base en 111.

Salida del aplicador:

```text
MIGRACIONES APLICADAS: 109
TABLAS BASE: 111
```

## Arranque real y doctor

```text
$ .cursor/skills/verify-orbit/helpers/orbit-verify launch --run-id fase1-corregida
{"run_id": "fase1-corregida", "pid": 2282151, "port": 18010,
 "base_url": "http://127.0.0.1:18010", "db": "orbit_verify_fase1_corregida",
 "evidence_dir": ".../evidence/fase1-corregida"}

$ .cursor/skills/verify-orbit/helpers/orbit-verify doctor --run-id fase1-corregida
{
  "run_id": "fase1-corregida",
  "ok": true,
  "pid": 2282151,
  "port": 18010,
  "base_url": "http://127.0.0.1:18010",
  "cmdline": "/tmp/orbit-venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 18010 ",
  "health": "{\"status\":\"ok\"}",
  "fallos": []
}

$ .cursor/skills/verify-orbit/helpers/orbit-verify cleanup --run-id fase1-corregida
{"cleaned_run_id": "fase1-corregida", "killed_pid": 2282151,
 "dropped_db": "orbit_verify_fase1_corregida",
 "evidence_still_at": ".../evidence/fase1-corregida"}
```

- `/health` respondio `{"status":"ok"}` (200) y el doctor lo sello con `ok: true` y `fallos: []`.
- `cleanup` mato solo el PID de este run y borro su base; no toco evidencia ni otro puerto.
- El puerto usado fue `18010` en `127.0.0.1`, nunca `8010` ni `10.13.13.1`.

## Limpieza y diff

- Cluster PostgreSQL 16 temporal eliminado: contenedor `orbit-t10-pg` borrado, puerto
  `55455` sin respuesta, `/tmp/orbit-t10` borrado, sin procesos `pytest`/`uvicorn`
  residuales y sin directorios de secretos temporales.
- `git status --short`: limpio antes de agregar este informe.
- `git diff --check`: limpio (sin errores de espacio en blanco).
- `graphify-out/graph.json` no existe en este commit; no se ejecuto `graphify update .`
  ni se agrego ruido generado.

## Notas P2 y seguimiento

1. **Fuera de alcance de Task 1 (anotado en PR #880):** `desplegar --ensayo` evalua la
   sonda de `0107` antes de que exista `meli_ads_propuesta`, y el rollback reanudado
   deja pendientes `0111`/`0107` porque su sonda castea `regclass` de objetos ya
   revertidos. No se tocaron `desplegar.sh` ni `rollback.sh`; queda como follow-up
   propio.
2. **Task 7 (PR #877):** el desfase de importacion de `AHORA` que reproducia los 5
   fallos se documento con un plugin de prueba; en corridas cortas esas pruebas ya
   pasaban antes del cambio. P2 de documentacion del entorno, no de producto.
3. **Task 9 (PR #878):** en este host solo hay binarios PostgreSQL 18; el DSN de la
   suite es PostgreSQL 16 y la prueba JEV elige el bindir de la misma version mayor
   cuando existe y cae a `pg_config`. La reversa JEV corrio en un cluster propio
   (PG18 en este host) y paso; el SQL de reversa es independiente de la version y el
   esquema canonico de la suite se midio en PG16 (111 tablas).
4. **DSN de laboratorio:** dos pruebas exigen password en `ORBIT_TEST_DSN`. El DSN
   canonico de `verify/Launch.md` (`orbit:orbit@`) es el valido para la suite; no se
   cambio codigo ni prueba por esta diferencia de entorno.

## Veredicto

Fase 1 **pasa**:

- Suite completa: `7681 passed, 0 failed, 0 skipped`.
- `verify/`: `20 passed`.
- Ruff check y format: PASS (654 archivos).
- `pre-commit run --all-files`: PASS.
- 109 migraciones canonicas y 111 tablas base.
- Arranque real: `/health` 200, `doctor` `ok: true` y `fallos: []`.
- Cero P0/P1 abiertos. Los P2 anteriores quedan como notas de seguimiento.
- Cero escrituras externas y cero despliegues.
