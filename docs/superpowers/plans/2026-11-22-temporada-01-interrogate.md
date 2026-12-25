# TEMPORADA 01 Interrogate Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` (o `superpowers:subagent-driven-development`) junto con `poteto-mode` (`/Users/dn/.agents/pstack-oficial/skills/poteto-mode/SKILL.md` y `worker.md`) para implementar este plan tarea por tarea. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Corregir los 18 hallazgos verificados por `/interrogate` sobre TEMPORADA 01 (base `master` `6d34068c`) en 3 olas (8 tareas) con pruebas rojo-primero (Regla 9), `poteto-mode` y revisión fresca de Opus por ola.

**Architecture:** Tres ramas locales apiladas sobre `master` (`fix/temporada-01-interrogate-ola-1`, `fix/temporada-01-interrogate-ola-2`, `fix/temporada-01-interrogate-ola-3`), manteniendo `app/optimizer/` 100 % puro (sin SQL ni I/O), una única fuente de días de ingesta de campañas (`app/lecturas_historia.py:ultimos_dias_ingesta_campanas`) y la separación TX2 (solo lectura) / TX3 (escritura atómica) en `app/cycle.py`.

**Tech Stack:** Python 3.12 (`uv run --frozen`), FastAPI, PostgreSQL 16 local (`127.0.0.1:5432`, `psycopg` 3), `pytest`, `ruff` (`line-length = 100`), `pre-commit`, `graphify`.

**Spec (18 hallazgos verificados sobre `master` `6d34068c`):**
1. **[CRÍTICA]** `app/cycle.py:613` — `temporada_io.abre_efectos` corre fuera de la guarda `modo.modo == "live"`: con `ads_optimizer_mode='shadow'` y `ads_temporada_<plat>='live'` abre `temporada_efecto` en ciclo 1 y revienta ciclo 2+ con `UniqueViolation` (`temporada_efecto_uno_pendiente`).
2. **[ALTA]** Divergencia 3 vías en `ads_campana_topada` (7 días con ingesta): `lee_plataforma` deriva `dias` de keywords/targets, `presupuestos_campanas_hoy` de todas las entidades (14 días), y `pantalla_dinero.lee_campanas` solo de campañas `ENABLED` (30 días); además `cuenta_dias_topados` inventa `Decimal(0)` en días faltantes y cuenta `presupuesto_diario == 0` como topado.
3. **[ALTA]** `app/optimizer/temporada_presupuesto.py:195-214` (`propuesta_presupuesto`): con episodio de baja cerrado (`antes is not None`) donde el presupuesto siguió `< antes` (`200 -> 140`), aplicar `+25 %` (`140 -> 175 <= 200`) vuelve a proponer `+25 %` en cada recarga (`175 -> 218.75`, etc.); y bajar en previa tras haber subido antes (`300 -> 400 -> 350`) suprime falsamente la propuesta.
4. **[ALTA]** `app/optimizer/recuperacion.py:216-221` (`techo_conocido`): cuando `caso.recuperacion is None`, ignora todas las `cad.manos_del_dueno`, doblando `techo_de_baja` (`20 -> dueño 10 -> baja 7.00` da techo `14.00` en vez de `7.00`).
5. **[ALTA]** `app/lecturas_caso.py:767-786` (`cerca_hoja`): `if filas_tramos_cerca:` es falsy cuando todas las hojas cercadas tienen 0 filas post-cerca (cae a `evid_sin_cerca` pre-cerca), y `_niveles_de` revisa `_completo(desde, ant_hasta, dias)` desde `D-90` en vez de `max(desde, cercas[hoja])` (huecos anteriores a la cerca envenenan `antiguo`).
6. **[ALTA]** Día de salida de baja: (a) TX2 lee `reactivaciones_pendientes` (`WHERE e.cerrado_el IS NOT NULL`) antes de que TX3 cierre el episodio en `registra_ciclo`, emitiendo 0 `resume` el día de salida y retrasándolos a día +1; (b) `app/cycle.py:668` pasa `len(contadores.propuestas_campana)` (módulo ADS PROTECCION 01) a `temporada.aviso_del_dia(..., propuestas=...)` en vez de las propuestas reales de presupuesto de temporada.
7. **[ALTA]** `app/cycle_recorrido.py:239-243`: keyword inerte con `efecto_en_vuelo=True` pasa el filtro de inertes, entra al juicio sin `caso.temporada` (`con_temporada=not efecto_en_vuelo`) y puede emitir `pause` live.
8. **[ALTA]** `app/optimizer/politica.py:312`: en temporada alta pasa `caso` (meta base 20 %) en vez de `caso_j` (`meta_alta` 25 %) a `_freno_trayectoria`, haciendo que R16b frene R6 normal mientras R6r avanza.
9. **[ALTA]** `app/cycle_serializacion.py:403-412` (`_proteccion_activa`): omite `exceso_minimo=pausa.exceso_minimo` al llamar `bid.decide_pause`, perdiendo episodios de protección por venta reciente en temporada baja (`mult_baja=2`).
10. **[ALTA]** `app/lecturas_historia.py:38-60, 225-266`: `_SQL_MANOS_EXTERNAS` y `_SQL_FINES` ignoran `visto_el` (rompe replay bitemporal), y `_SQL_EPISODIO_ABIERTO_VIEJO` solo consulta `cerrado_el IS NULL` (episodio cerrado hace >365 días con hoja aún sin fin pierde `RestauracionPendiente`).
11. **[ALTA]** `app/apply_ajustes.py:180-303`: (a) fallo al adquirir `pg_try_advisory_xact_lock` lanza `AjusteEnCurso` antes del `try/except: conn.rollback()`, dejando `conn` en `INTRANS`; (b) `_SQL_AJUSTE_POSTERIOR` exige `confirmado_el IS NOT NULL`, por lo que una orden posterior pendiente no bloquea una orden vieja sobre el mismo campo; (c) `_aplica_y_confirma` no re-lee `config_vigente` vs `previa` bajo el candado antes del PUT.
12. **[MEDIA-ALTA]** `app/temporada_io.py:390-398` (`estampa`): estampa `temporada_episodio_id` en toda decisión pendiente sin filtrar por `MOTIVOS_TEMPORADA` ni pausas con `fase_hoja == "baja"`, contaminando `v_cambio_bid.episodio_id` en bids normales.
13. **[MEDIA]** `app/cycle_recorrido.py:676`: omite cargar `topada_r` cuando `ads_temporada_<plat>='shadow'` y `ads_recuperacion` está apagada, dejando `caso_sombra.presupuesto=None` sin simular `presupuesto_topado`.
14. **[MEDIA]** `app/optimizer/temporada_calendario.py:139-141` (`eventos`): emite `prepara_alta` dentro de un bloque `alta` activo cuando dos bloques `alta` quedan separados por un hueco normal menor que `dias_preparacion`.
15. **[MEDIA]** `app/optimizer/temporada_config.py:255-268` (`_identificadores`): sin tope superior; IDs > `bigint` (`9_223_372_036_854_775_807`) pasan `valida` y revientan el ciclo/dashboard con `NumericValueOutOfRange`.
16. **[MEDIA]** `app/dashboard_temporada.py:68-105` (`estado_de_baja`): cuenta decisiones cerradas en `decision_sin_aplicar` / `temporada_exclusion` como `pendientes` para siempre, y cuenta keywords `ENABLED` dentro de campañas/ad groups `PAUSED` en `sin_tocar`.
17. **[MEDIA]** `app/config_write.py:515-522` (`_aplica_recuperacion`): descarta el `int` normalizado de `memoria_recuperacion_desde_settings` y persiste `float`/`str` crudo (`180.0`, `"365"`) en JSONB, creando versiones duplicadas.
18. **[BAJA]** `app/optimizer/cortes.py:224-225` (`piso_corte`): ejecuta `math.ceil(Decimal(piso) * mult_baja)` aun cuando `mult_baja == Decimal(1)`, alterando `411.500 -> 412`.

## Global Constraints

- **Reglas `poteto-mode` (`/Users/dn/.agents/pstack-oficial/skills/poteto-mode/SKILL.md` y `worker.md`) obligatorias** para orquestador, implementador y revisor. Todo kickoff de agente empieza en su línea 1 con `Read /Users/dn/.agents/pstack-oficial/skills/poteto-mode/worker.md before anything else.`.
- **Reglas de Orbit (`AGENTS.md`):**
  - Español claro en comentarios, docstrings y pruebas, **sin acentos en el código** (solo copy/frases de usuario existentes llevan acentos).
  - `ruff format` + `ruff check` (`line-length = 100`) y `pre-commit` en verde.
  - Prohibido `float` para dinero o métricas (`Decimal` + `(valor, moneda)`). Dato faltante = `None` o fila no escrita, nunca cero inventado.
  - Regla 9 / TDD estricto: cada hallazgo lleva prueba de regresión que falla primero contra el código anterior y pasa tras el arreglo mínimo.
  - `app/optimizer/` 100 % puro (`tests/test_architecture.py` verde); ningún módulo modificado > 900 líneas.
  - Si existe `graphify-out/graph.json`, correr `graphify query "<pregunta>"` antes del primer grep/lectura; actualizar al final con `graphify update .` sin commitear `graphify-out/`.
  - **Prohibido push a `master`, merge o `desplegar.sh` sin confirmación explícita de David.** No commitear `.superpowers/` ni archivos temporales.
- **Fallo preexistente conocido en `master` (`6d34068c`):** `tests/test_pause_economica.py` falla por stubs viejos de `Conn` contra `settings_vigentes` (PR #706). No tocar salvo que sea necesario; reportarlo en una línea si aparece.

## Review Focus

1. **Presupuesto diario igual a cero o día sin fila de campaña en `cuenta_dias_topados`**: si una campaña tiene `presupuesto_diario = Decimal(0)` o no tiene fila de métrica en alguno de los últimos 7 días con ingesta, nunca debe contar como día topado ni inventar `Decimal(0)` como gasto real (cubierto en Task 3).
2. **Transición exacta de restauración `bajo -> antes` vs subida real en `propuesta_presupuesto`**: restaurar `210 -> 300` al cerrar baja NO debe bloquear la primera propuesta de alta (`300 -> 375`), mientras que aplicar `140 -> 175` sin restaurar a `200` SÍ debe bloquear una segunda propuesta (`175 -> 218.75`), y bajar `400 -> 350` en previa con `antes = 300` NO debe suprimir la propuesta (cubierto en Task 2).
3. **Ciclo en día de salida de baja en modo `shadow` global vs `live`**: en `shadow` global no debe abrir `temporada_efecto`, ni cerrar episodio, ni insertar `resume` live; en `live` sí debe cerrar el episodio y emitir `resume` en el mismo ciclo de salida sin esperar al día +1 (cubierto en Task 1 y Task 4).
4. **Orden concurrente pendiente sobre el mismo campo en `apply_ajustes`**: si existen dos órdenes `id1 < id2` ambas pendientes (`confirmado_el IS NULL`) para la misma campaña y el mismo campo, intentar aplicar `id1` debe fallar cerrado con `AjusteEnCurso` (409) sin mandar PUT, y un fallo de advisory lock debe dejar `conn` en estado `IDLE` (cubierto en Task 6).
5. **Replay bitemporal (`visto_el`) de manos externas y fines**: eventos en `temporada_exclusion`, `reactivacion_manual` y `temporada_fin_reduccion` creados después de `visto_el` no deben aparecer en `HistoriaBid`, y un episodio cerrado hace >365 días cuya hoja todavía no tiene fin debe seguir cubierto por `desde_historia` (cubierto en Task 5).

---

## Ola 1 — Crítico + dinero, pujas y protecciones del ciclo (rama `fix/temporada-01-interrogate-ola-1` desde `master`)

### Task 1: Kill switch `shadow`, inertes con efecto en vuelo y `exceso_minimo` en protección (#1, #7, #9)

**Files:**
- Modify: `app/cycle.py:576-615`
- Modify: `app/cycle_recorrido.py:222-244`
- Modify: `app/cycle_serializacion.py:384-422`
- Test: `tests/test_temporada01_b.py`, `tests/test_temporada01_d.py`, `tests/test_temporada01_f.py`, `tests/test_cycle.py`

**Interfaces:**
- Consumes: `temporada_io.abre_efectos(conn, episodio_id, pendientes, ids)`, `bid.decide_pause(..., exceso_minimo=...)`
- Produces: TX3 guarda `temporada_live = plat_t is not None and plat_t.en_vivo and modo.modo == "live"` y solo llama `abre_efectos` si `temporada_live`; `cycle_recorrido._procesa_decisora` salta inertes con `efecto_en_vuelo=True`; `_proteccion_activa` pasa `exceso_minimo=pausa.exceso_minimo`.

- [ ] **Step 1: Write failing tests for #1, #7, #9**

1. `test_shadow_global_no_abre_temporada_efecto_ni_falla_segundo_ciclo` (`tests/test_temporada01_b.py`): episodio abierto previo + `ads_optimizer_mode='shadow'` y `ads_temporada_amazon_mx='live'`; corre 2 ciclos consecutivos y afirma `status == 'done'` en ambos y `COUNT(*) FROM temporada_efecto == 0`.
2. `test_inerte_con_efecto_en_vuelo_se_salta_como_inerte_sin_pausa` (`tests/test_temporada01_d.py`): llama `cycle_recorrido._procesa_decisora` con entidad en `inertes`, `efecto_en_vuelo=True`, `EntradaPendiente(destino=Decimal("5.60"))` y conexión trampa que falla si intenta entrar al juicio; afirma `skips_entidad[MOTIVO_ENTIDAD_INERTE] == 1` y `pendientes == []`.
3. `test_proteccion_activa_respeta_exceso_minimo_de_baja` (`tests/test_temporada01_d.py`): llama `cycle_serializacion._proteccion_activa` con `InsumosPausa(..., politica_economica=POLITICA_PAUSE_ECONOMICA, exceso_minimo=2 * EXCESO_MINIMO["MXN"])`, gasto intermedio (`EXCESO_MINIMO["MXN"] + 100`), `orders=0` y `InsumosProteccion` con `version=proteccion.VERSION_PROTECCION_VENTA` y venta reciente; afirma `activa is True` y `len(contadores.protecciones) == 1`.

- [ ] **Step 2: Run tests to verify all 3 fail on `6d34068c`**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_d.py -k "shadow_global_no_abre or inerte_con_efecto_en_vuelo or proteccion_activa_respeta_exceso_minimo"`
Expected: 3 FAILED (`UniqueViolation`, `AssertionError` trampa, `assert False is True`).

- [ ] **Step 3: Implement minimal fixes in `app/cycle.py`, `app/cycle_recorrido.py`, `app/cycle_serializacion.py`**

1. `app/cycle.py`: `temporada_live = plat_t is not None and plat_t.en_vivo and modo.modo == "live"`, envolver `temporada_io.abre_efectos(...)` con `if temporada_live:`.
2. `app/cycle_recorrido.py:239`: `entran_inertes = temporada_viva and not efecto_en_vuelo and tiene_pendiente_t`.
3. `app/cycle_serializacion.py:403-412`: añadir `exceso_minimo=pausa.exceso_minimo` en `bid.decide_pause(...)`.

- [ ] **Step 4: Run targeted test suite to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_d.py tests/test_temporada01_f.py tests/test_cycle.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/cycle.py app/cycle_recorrido.py app/cycle_serializacion.py tests/test_temporada01_b.py tests/test_temporada01_d.py
git commit -m "fix(temporada): guarda shadow en abre_efectos, inertes en vuelo y exceso_minimo en proteccion"
```

---

### Task 2: Política pura — `techo_conocido` sin `recuperacion`, R16b con `caso_j` y `ya_subio` en `propuesta_presupuesto` (#3, #4, #8)

**Files:**
- Modify: `app/optimizer/recuperacion.py:208-224`
- Modify: `app/optimizer/politica.py:305-315`
- Modify: `app/optimizer/temporada_presupuesto.py:188-218`
- Test: `tests/test_temporada01_c.py`, `tests/test_temporada01_d.py`, `tests/test_temporada01_g.py`, `tests/test_optimizer_politica.py`

**Interfaces:**
- Consumes: `recuperacion.techo_conocido(caso, *, hasta=None, cadena=None)`, `politica.decide(caso)`, `temporada_presupuesto.propuesta_presupuesto(...)`
- Produces: misma firma pública; `techo_conocido` usa `cad.manos_del_dueno` completas cuando `inicio_memoria is None`; `politica.decide` pasa `caso_j` a `_freno_trayectoria`; `propuesta_presupuesto` unifica `ya_subio` excluyendo solo la transición exacta `bajo_episodio -> antes`.

- [ ] **Step 1: Write failing tests for #3, #4, #8**

1. `test_techo_conocido_sin_recuperacion_respeta_mano_del_dueno` (`tests/test_temporada01_c.py`): `recuperacion=None`, cambio viejo `20.00`, `ManoExterna(..., bid_visto=Decimal("10.00"))`, entrada de baja `10.00 -> 7.00`; afirma `techo_conocido(caso, hasta=ts_entrada) == Decimal("10.00")` y `temporada.techo_de_baja(caso) == Decimal("7.00")`.
2. `test_r16b_en_temporada_alta_usa_meta_alta_de_caso_j` (`tests/test_temporada01_d.py`): caso completo (`propia`, `grupo`, `cuenta`, `precio=PrecioVentana(Decimal("200"), 100)`, `historia=HistoriaBid(...)`) en fase `alta` con `target_acos_pct=Decimal("20")`, `meta_alta_pct=Decimal("25")` y `EpisodioEconomico(version=VERSION_ECONOMIA_CAMBIO_V2, estado="maduro", ...)` con ACoS post = 22 % (`20 < 22 <= 25`); afirma `isinstance(politica.decide(caso), politica.Mover)` y `factor > 0` (falla antes con `Mantener('subida_sin_economia')`).
3. `test_propuesta_presupuesto_no_repite_subida_bajo_antes_ni_suprime_recorte_en_previa` (`tests/test_temporada01_g.py`):
   - Baja cerrada `200 -> 140`, luego `175` en previa → `None` (no propone `218.75`).
   - Baja cerrada `200 -> 140`, restauración exacta `140 -> 200` en previa → propone `250.00`.
   - Baja cerrada `antes=300`, subió a `400` antes de previa y bajó a `350` en previa → propone `437.50`.

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py -k "techo_conocido_sin_recuperacion or r16b_en_temporada_alta or no_repite_subida_bajo_antes"`
Expected: 3 FAILED (`Decimal('20.00') == Decimal('10.00')`, `Mantener(motivo='subida_sin_economia')`, `PropuestaPresupuesto(..., 218.75)`).

- [ ] **Step 3: Implement minimal fixes in `recuperacion.py`, `politica.py`, `temporada_presupuesto.py`**

1. `app/optimizer/recuperacion.py:216-221`: `en_memoria = cad.manos_del_dueno if inicio_memoria is None else tuple(m for m in cad.manos_del_dueno if m >= inicio_memoria)`.
2. `app/optimizer/politica.py:312`: `_freno_trayectoria(caso_j, ultimo, efecto, factor)`.
3. `app/optimizer/temporada_presupuesto.py:194-213`: calcular `bajo_episodio` solo si `episodio is not None and episodio.cerrado_el is not None and antes is not None and antes > 0`, y usar un único bucle consecutivo sobre `cambios_alto` desde `previo = base_alto` ignorando únicamente `bajo_episodio is not None and previo == bajo_episodio and m == antes`.

- [ ] **Step 4: Run targeted tests to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py tests/test_optimizer_politica.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/optimizer/recuperacion.py app/optimizer/politica.py app/optimizer/temporada_presupuesto.py tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py
git commit -m "fix(optimizer): techo_conocido sin recuperacion, R16b con meta_alta y ya_subio en presupuesto"
```

---

### Task 3: Cerca por hoja (`lecturas_caso.py`) y fuente única de días de ingesta para «campaña topada» (#2, #5)

**Files:**
- Modify: `app/optimizer/temporada_presupuesto.py:42-64`
- Modify: `app/lecturas_historia.py:301-385`
- Modify: `app/lecturas_caso.py:50-62, 760-787`
- Modify: `app/pantalla_dinero.py:20-26, 427-445`
- Test: `tests/test_temporada01_c.py`, `tests/test_temporada01_d.py`, `tests/test_temporada01_g.py`, `tests/test_lecturas_caso.py`, `tests/test_pantalla_dinero.py`, `tests/test_avisos_campana.py`

**Interfaces:**
- Consumes: `temporada.cuenta_dias_topados(ultimos_7, gasto_por_dia, historial, topada)`
- Produces:
  - `app/lecturas_historia.py:ultimos_dias_ingesta_campanas(conn: Conexion, plataforma: Plataforma, hasta: dt.date, *, limite: int = 7, visto_el: dt.datetime | None = None) -> tuple[dt.date, ...]`
  - Conserva la firma de `_presupuesto_campanas(conn, plataforma, dias, topada, visto_el=None)` para compatibilidad con tests unitarios existentes; `lee_plataforma`, `presupuestos_campanas_hoy` y `pantalla_dinero.lee_campanas` alimentan los días desde `ultimos_dias_ingesta_campanas`.

- [ ] **Step 1: Write failing tests for #5, #2 y Review Focus #1**

1. `test_cerca_hoja_sin_filas_post_cerca_deja_propia_none_y_hueco_pre_cerca_no_envenena_antiguo` (`tests/test_temporada01_d.py`):
   - Caso A: hoja con `entra_temporada_baja` confirmada ayer (`cerca = hoy > ayer`, 0 filas en `_SQL_TRAMOS_CERCA`) → `lect._por_hoja.get(kw) is None`.
   - Caso B: hoja con `entra_temporada_baja` confirmada en `D-50` (`cerca = D-49`), hueco de ingesta en `D-80` (pre-cerca) y días completos `D-49..ayer` → `ev.antiguo.clics is not None`.
2. `test_dias_topados_coincide_en_motor_cola_y_pantalla_dinero` (`tests/test_temporada01_c.py`): campaña `ENABLED` con 5 días topados (`D-8..D-4`) + 2 días no topados (`D-3..D-2`), campaña `PAUSED` con métrica en `D-1`, y keyword con métricas solo `D-10..D-4`; afirma `motor_dias == cola_dias == pantalla_dias == 4`.
3. `test_cuenta_dias_topados_omite_dia_sin_fila_y_presupuesto_cero` (`tests/test_temporada01_g.py`): `presupuesto_diario = Decimal("0")` con `{}` y con `{dias[0]: Decimal("0")}` devuelven `0` (antes devolvía `7`).

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py -k "cerca_hoja_sin_filas or dias_topados_coincide or omite_dia_sin_fila"`
Expected: 3 FAILED.

- [ ] **Step 3: Implement minimal fixes in `temporada_presupuesto.py`, `lecturas_historia.py`, `lecturas_caso.py`, `pantalla_dinero.py` + test fixtures**

1. `app/optimizer/temporada_presupuesto.py:57-62`: `if dia not in gasto_por_dia: continue`; exigir `presup_dia is not None and presup_dia > 0 and gasto_dia >= topada.pct * presup_dia`.
2. `app/lecturas_historia.py`: añadir `_SQL_DIAS_INGESTA_CAMPANAS` y `ultimos_dias_ingesta_campanas(...)` (orden ascendente, respetando `visto_el`); actualizar `presupuestos_campanas_hoy` para usarla.
3. `app/lecturas_caso.py`: importar `ultimos_dias_ingesta_campanas`, pasar `frozenset(ultimos_dias_ingesta_campanas(conn, plataforma, ayer, visto_el=visto_el))` a `_presupuesto_campanas`; en `_niveles_de` aceptar `cercas_hoja` y usar `max(rec, cerca_h)` / `max(des, cerca_h)`; cambiar `if filas_tramos_cerca:` por `if cercas:`.
4. `app/pantalla_dinero.py`: usar `ultimos_7 = ultimos_dias_ingesta_campanas(conn, plataforma, hasta, limite=DIAS_TOPE)` y consultar `_SQL_GASTO_DIARIO` desde `min(desde, ultimos_7[0]) if ultimos_7 else desde` hasta `hasta`.
5. Actualizar stubs/fixtures que antes dependían de inventar gasto 0 de campaña:
   - `tests/test_pantalla_dinero.py:_lee`: añadir fila simulada `dias_gasto` para la consulta `ultimos_dias_ingesta_campanas`.
   - `tests/test_temporada01_c.py`: sembrar `camp` en `_siembra_metricas` en `test_temporada01_c_recupera_con_evidencia` y `test_temporada01_c_techo_de_baja_comparte_el_caso_d` (con la fuente real de campañas, sin métricas de campaña `presupuesto_topado` devuelve `None` fail-closed).

- [ ] **Step 4: Run targeted tests + architecture check**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py tests/test_lecturas_caso.py tests/test_pantalla_dinero.py tests/test_avisos_campana.py tests/test_architecture.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit + Review Gate Ola 1 (Opus)**

```bash
git add app/optimizer/temporada_presupuesto.py app/lecturas_historia.py app/lecturas_caso.py app/pantalla_dinero.py tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_temporada01_g.py tests/test_pantalla_dinero.py
git commit -m "fix(temporada): cerca por hoja sin caida a pre-cerca y fuente unica de dias topados"
```

---

## Ola 2 — Salida de baja, historia bitemporal, ajustes y práctica (rama `fix/temporada-01-interrogate-ola-2`, apilada sobre Ola 1)

### Task 4: Reactivaciones el día de salida, aviso con propuestas reales y `estampa` filtrado (#6, #12)

**Files:**
- Modify: `app/cycle.py:575-673`
- Modify: `app/cycle_recorrido.py:660-667`
- Modify: `app/temporada_io.py:390-399`
- Test: `tests/test_temporada01_b.py`, `tests/test_temporada01_f.py`, `tests/test_cycle.py`

**Interfaces:**
- Consumes: `temporada_io.registra_ciclo(...)`, `temporada_io.reactivaciones_pendientes(...)`, `pantalla_dinero.lee_campanas(...)`
- Produces: `temporada_io.estampa(pendiente, episodio_id)` filtra por `MOTIVOS_TEMPORADA` o `pause` con `fase_hoja == "baja"`; `cycle.py` lee `reactivaciones_pendientes` en TX3 después de `registra_ciclo` y calcula `propuestas` con `pantalla_dinero.lee_campanas`.

- [ ] **Step 1: Write failing tests for #6a, #6b, #12**

1. `test_dia_de_salida_cierra_episodio_y_reactiva_en_el_mismo_ciclo` (`tests/test_temporada01_f.py`): episodio abierto en baja con keyword pausada en esa baja; corre el ciclo el día exacto de `restaura` en `live`; afirma que el episodio queda cerrado, se inserta decisión `resume` en ESE mismo ciclo y el aviso reporta la reactivación.
2. `test_aviso_temporada_cuenta_propuestas_temporada_y_no_proteccion_campana` (`tests/test_temporada01_f.py`): campaña sana evaluada por ADS PROTECCION 01 sin `propuesta_temporada` (y/o campaña con propuesta real de temporada); afirma que el texto de `aviso_del_dia` usa el conteo real de propuestas de temporada y no `len(contadores.propuestas_campana)`.
3. `test_estampa_no_contamina_decision_normal_con_episodio` (`tests/test_temporada01_b.py`): `temporada_io.estampa` sobre `bid` con motivo `"bajo_target"` y `pause` con `fase_hoja == "normal"` no añade `temporada_episodio_id`; sobre `entra_temporada_baja` y `pause` con `fase_hoja == "baja"` sí lo añade.

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_f.py -k "dia_de_salida_cierra_episodio or aviso_temporada_cuenta_propuestas or estampa_no_contamina"`
Expected: 3 FAILED.

- [ ] **Step 3: Implement minimal fixes in `app/cycle.py`, `app/cycle_recorrido.py`, `app/temporada_io.py`**

1. `app/cycle_recorrido.py:664-666`: eliminar la lectura prematura de `contadores.reactivaciones` en TX2.
2. `app/cycle.py`: en TX3 dentro de `if temporada_live:`, tras `temporada_io.registra_ciclo(...)`, ejecutar `contadores.reactivaciones = temporada_io.reactivaciones_pendientes(conn, platform, plat_t.config.mantener_pausadas)` y luego construir las `pendiente_reactivacion` y estampar.
3. `app/cycle.py:658-670`: calcular `propuestas_t` desde `pantalla_dinero.lee_campanas(conn, plataforma=platform, desde=ayer - dt.timedelta(days=pantalla_dinero.DIAS_UBICACION - 1), hasta=ayer, settings=settings)` contando `f.propuesta_temporada is not None` y pasarlo a `temporada.aviso_del_dia(..., propuestas=propuestas_t)`.
4. `app/temporada_io.py:390-399`: filtrar `estampa` igual que `_estampa_temporada` (`motivo in MOTIVOS_TEMPORADA` o `pendiente.kind == "pause"` con `fase_hoja == "baja"`).

- [ ] **Step 4: Run targeted tests to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_f.py tests/test_cycle.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/cycle.py app/cycle_recorrido.py app/temporada_io.py tests/test_temporada01_b.py tests/test_temporada01_f.py
git commit -m "fix(temporada): reactivaciones en dia de salida, propuestas reales en aviso y estampa filtrado"
```

---

### Task 5: Historia bitemporal (`visto_el`), episodios cerrados >365d y presupuesto en práctica (#10, #13)

**Files:**
- Modify: `app/lecturas_historia.py:38-60, 225-266`
- Modify: `app/cycle_recorrido.py:676-677`
- Test: `tests/test_temporada01_b.py`, `tests/test_temporada01_c.py`, `tests/test_temporada01_d.py`, `tests/test_lecturas_caso.py`

**Interfaces:**
- Consumes: `temporada_exclusion.detectada_el`, `reactivacion_manual.detectada_en`, `temporada_fin_reduccion.cerrado_el`, `v_cambio_bid`
- Produces: `_historia_temporada` filtra manos externas y fines por `visto_el` y extiende `desde_historia` a episodios cerrados >365d con hojas aún sin fin; `cycle_recorrido` carga `topada_r` si `modo_r is not None or modo_t is not None`.

- [ ] **Step 1: Write failing tests for #10a, #10b, #13**

1. `test_historia_temporada_bitemporal_filtra_manos_y_fines_futuros` (`tests/test_temporada01_b.py`): inserta `temporada_exclusion`, `reactivacion_manual` y `temporada_fin_reduccion` con timestamps `> visto_el`; llama `lee_plataforma(..., visto_el=visto_el)` y afirma que `HistoriaBid` no los incluye.
2. `test_historia_cubre_episodio_cerrado_mayor_365d_sin_fin_de_reduccion` (`tests/test_temporada01_b.py`): episodio abierto hace 400 días y cerrado hace 370 días con cambio confirmado `entra_temporada_baja` y sin fila en `temporada_fin_reduccion`; afirma que `desde_historia <= abierto_el.date()` y `lecturas.pendiente(...)` devuelve `RestauracionPendiente`.
3. `test_temporada_shadow_sin_recuperacion_simula_presupuesto_topado` (`tests/test_temporada01_c.py`): `ads_temporada_amazon_mx='shadow'` sin `ads_bid_recuperacion_amazon_mx` con campaña topada; afirma que el caso sombra lleva `presupuesto is not None`.

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_c.py -k "bitemporal_filtra_manos or episodio_cerrado_mayor_365d or temporada_shadow_sin_recuperacion"`
Expected: 3 FAILED.

- [ ] **Step 3: Implement minimal fixes in `app/lecturas_historia.py` and `app/cycle_recorrido.py`**

1. `app/lecturas_historia.py`: añadir filtros opcionales `<= visto_el` en `_SQL_MANOS_EXTERNAS` (`x.detectada_el <= %s`, `r.detectada_en <= %s`) y `_SQL_FINES` (`f.cerrado_el <= %s`); ampliar `_SQL_EPISODIO_ABIERTO_VIEJO` para cubrir también `min(e.abierto_el)` de episodios (abiertos o cerrados) con reducción confirmada en `v_cambio_bid` sin fila en `temporada_fin_reduccion` (respetando `visto_el`).
2. `app/cycle_recorrido.py:676`: cambiar `if modo_r is not None or modo_t == "live":` por `if modo_r is not None or modo_t is not None:`.

- [ ] **Step 4: Run targeted tests to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_b.py tests/test_temporada01_c.py tests/test_temporada01_d.py tests/test_lecturas_caso.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/lecturas_historia.py app/cycle_recorrido.py tests/test_temporada01_b.py tests/test_temporada01_c.py
git commit -m "fix(temporada): historia bitemporal con visto_el, episodios >365d sin fin y presupuesto en shadow"
```

---

### Task 6: Atomicidad, orden posterior pendiente y re-verificación bajo candado en `apply_ajustes.py` (#11)

**Files:**
- Modify: `app/apply_ajustes.py:180-305`
- Test: `tests/test_temporada01_g.py`, `tests/test_aplica_ajuste.py`, `tests/test_campana_ajustes.py`

**Interfaces:**
- Consumes: `config_vigente(conn, campana_id)`, `coincide_campo(ajuste, vigente, previa)`
- Produces: `_aplica_y_confirma` deja `conn` en `IDLE` al fallar lock (`conn.rollback()`), rechaza con `AjusteEnCurso` si existe orden posterior pendiente o confirmada en el mismo campo, y re-verifica `config_vigente` vs `previa` bajo el candado lanzando `HuellaDesactualizada` si cambió fuera.

- [ ] **Step 1: Write failing tests for #11a, #11b, #11c**

1. `test_aplica_y_confirma_lock_ocupado_hace_rollback_y_deja_idle` (`tests/test_temporada01_g.py`): otra conexión retiene el advisory lock; `_aplica_y_confirma` lanza `AjusteEnCurso` y deja `conn_tx.info.transaction_status == pq.TransactionStatus.IDLE`.
2. `test_orden_posterior_pendiente_en_mismo_campo_bloquea_orden_vieja` (`tests/test_temporada01_g.py`): dos filas pendientes `id1 < id2` para la misma campaña y campo; `_aplica_y_confirma` para `id1` lanza `AjusteEnCurso` sin ejecutar PUT.
3. `test_aplica_y_confirma_relee_vigente_bajo_candado_y_aborta_si_cambio` (`tests/test_temporada01_g.py`): nueva observación en `ads_campana_config_observation` con distinto valor del campo antes del lock; `_aplica_y_confirma` lanza `HuellaDesactualizada` sin ejecutar PUT.

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_g.py tests/test_aplica_ajuste.py -k "lock_ocupado_hace_rollback or orden_posterior_pendiente or relee_vigente_bajo_candado"`
Expected: 3 FAILED.

- [ ] **Step 3: Implement minimal fixes in `app/apply_ajustes.py`**

1. Si `not candado`: ejecutar `conn.rollback()` antes de `raise AjusteEnCurso(...)`.
2. Añadir `incluir_pendientes: bool = False` en `_superada(...)` (con `_SQL_AJUSTE_POSTERIOR_PENDIENTE_O_CONF`) y llamarlo con `incluir_pendientes=True` dentro de `_aplica_y_confirma`.
3. Bajo el candado, antes del PUT, re-leer `vigente_actual = config_vigente(conn, campana_id)` y si `vigente_actual is None or not coincide_campo(ajuste, vigente_actual, previa)` lanzar `HuellaDesactualizada("el vigente cambio antes de enviar el ajuste", None)`.

- [ ] **Step 4: Run targeted tests to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_g.py tests/test_aplica_ajuste.py tests/test_campana_ajustes.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit + Review Gate Ola 2 (Opus)**

```bash
git add app/apply_ajustes.py tests/test_temporada01_g.py
git commit -m "fix(ajustes): rollback al fallar lock, bloqueo por pendiente posterior y relectura bajo candado"
```

---

## Ola 3 — Calendario, validaciones, dashboard y multiplicador `1` (rama `fix/temporada-01-interrogate-ola-3`, apilada sobre Ola 2)

### Task 7: `prepara_alta` dentro de `alta`, rango `bigint` en `mantener_pausadas` y normalización `int` en `config_write` (#14, #15, #17)

**Files:**
- Modify: `app/optimizer/temporada_calendario.py:134-142`
- Modify: `app/optimizer/temporada_config.py:255-269`
- Modify: `app/config_write.py:513-523`
- Test: `tests/test_temporada01_a.py`, `tests/test_temporada01_f.py`, `tests/test_config_write.py`

**Interfaces:**
- Consumes: `temporada_calendario.resuelve(config, dia)`, `temporada_mod.memoria_recuperacion_desde_settings(...)`
- Produces: `eventos` nunca emite `prepara_alta` en fechas con `resuelve(config, fecha).fase == "alta"`; `_identificadores` exige `1 <= n <= 9_223_372_036_854_775_807`; `_aplica_recuperacion` guarda el `int` normalizado.

- [ ] **Step 1: Write failing tests for #14, #15, #17**

1. `test_eventos_no_emite_prepara_alta_durante_bloque_alta_anterior` (`tests/test_temporada01_a.py`): dos bloques `alta` separados por febrero normal (28 días) con `dias_preparacion = 30`; ningún evento `prepara_alta` cae con `resuelve(cfg, ev.fecha).fase == "alta"`, y se emite en el primer día real con `previa_alta=True`.
2. `test_identificadores_rechaza_id_fuera_de_bigint` (`tests/test_temporada01_a.py`): `valida` con `[10**30]` y `[2**63]` lanza `ValueError`; `[2**63 - 1]` pasa.
3. `test_aplica_recuperacion_normaliza_memoria_a_int` (`tests/test_config_write.py`): `proxima_config(..., recuperacion_memoria_dias="180")` y `180.0` persiste `int` `180` (`type(val) is int`) y repetir con `180` da 0 cambios.

- [ ] **Step 2: Run tests to verify all 3 fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_a.py tests/test_config_write.py -k "prepara_alta_durante_bloque_alta or id_fuera_de_bigint or normaliza_memoria_a_int"`
Expected: 3 FAILED.

- [ ] **Step 3: Implement minimal fixes in `temporada_calendario.py`, `temporada_config.py`, `config_write.py`**

1. `app/optimizer/temporada_calendario.py:139-141`: buscar el primer `dia_prep` en `[prep, bloque.inicio)` donde `resuelve(config, dia_prep).previa_alta` sea `True`; emitir `prepara_alta` solo si existe, no está en `restaura_en` y cae en `[desde, hasta)`.
2. `app/optimizer/temporada_config.py:255-268`: definir `BIGINT_MAX = 9_223_372_036_854_775_807` y exigir `1 <= n <= BIGINT_MAX`.
3. `app/config_write.py:515-522`: guardar `valor = temporada_mod.memoria_recuperacion_desde_settings({clave: memoria}, platform)` y comparar/escribir `valor`.

- [ ] **Step 4: Run targeted tests to verify green**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_a.py tests/test_temporada01_f.py tests/test_config_write.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/optimizer/temporada_calendario.py app/optimizer/temporada_config.py app/config_write.py tests/test_temporada01_a.py tests/test_config_write.py
git commit -m "fix(temporada): prepara_alta fuera de alta, limite bigint en ids y normalizacion int de memoria"
```

---

### Task 8: Conteos reales en `estado_de_baja` e identidad `mult_baja == 1` en `piso_corte` (#16, #18)

**Files:**
- Modify: `app/dashboard_temporada.py:68-105`
- Modify: `app/optimizer/cortes.py:224-226`
- Test: `tests/test_temporada01_a.py`, `tests/test_temporada01_d.py`, `tests/test_api_dashboard.py`, `tests/test_cortes.py`

**Interfaces:**
- Consumes: `decision_sin_aplicar`, `temporada_exclusion`, `ad_entity_state`, `cortes.piso_corte`
- Produces: `_SQL_ESTADO_BAJA_DECISIONES` excluye decisiones con cierre en `decision_sin_aplicar` o con hoja en `temporada_exclusion` para ese episodio; `_SQL_ESTADO_BAJA_KEYWORDS` solo cuenta hojas con `ad_group` y `campaign` `ENABLED` (sin duplicar ni romper `test_sql_del_modulo_dashboard_parsea_como_postgres`, usando solo `%s` posicionales); `piso_corte` conserva `Decimal` exacto cuando `mult_baja == 1`.

- [ ] **Step 1: Write failing tests for #16a, #16b, #18**

1. `test_estado_de_baja_excluye_sin_aplicar_y_campanas_pausadas` (`tests/test_temporada01_a.py`):
   - Keyword con decisión `entra_temporada_baja` cerrada en `decision_sin_aplicar` (`bid_cambiado_fuera`) → `pendientes == 0` y `confirmados == 0`.
   - Keyword `ENABLED` dentro de campaña `PAUSED` → `sin_tocar == 0`.
2. `test_piso_corte_mult_baja_uno_es_identidad_decimal` (`tests/test_cortes.py`): evidencia con AOV decimal (`411.500`); afirma `piso_corte(ev, "amazon_mx", mult_baja=Decimal("1")).piso_cost == piso_corte(ev, "amazon_mx", mult_baja=None).piso_cost == Decimal("411.500")`.

- [ ] **Step 2: Run tests to verify both fail**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_a.py tests/test_cortes.py -k "estado_de_baja_excluye or mult_baja_uno_es_identidad"`
Expected: 2 FAILED.

- [ ] **Step 3: Implement minimal fixes in `app/dashboard_temporada.py` and `app/optimizer/cortes.py`**

1. `app/dashboard_temporada.py`:
   - En `_SQL_ESTADO_BAJA_DECISIONES`: excluir decisiones con fila en `decision_sin_aplicar` (`AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar dsa WHERE dsa.decision_id = ultima.decision_id)`) y excluir no-confirmadas con fila en `temporada_exclusion` para el episodio estampado.
   - En `_SQL_ESTADO_BAJA_KEYWORDS`: verificar jerarquía `ad_group` (`e.parent_id`) y `campaign` (`ag.parent_id`) ambos `status = 'ENABLED'` (o usar `v_hoja_activa`, verificando su definición en `migrations/`).
2. `app/optimizer/cortes.py:224-225`: `if mult_baja is not None and mult_baja > 1:`.

- [ ] **Step 4: Run targeted tests + SQL parser + architecture**

Run: `PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_a.py tests/test_temporada01_d.py tests/test_api_dashboard.py tests/test_cortes.py tests/test_architecture.py`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit + Review Gate Ola 3 (Opus) + Cierre Global**

```bash
git add app/dashboard_temporada.py app/optimizer/cortes.py tests/test_temporada01_a.py tests/test_cortes.py
git commit -m "fix(temporada): conteos reales en estado_de_baja e identidad mult_baja=1 en piso_corte"
```

---

## Cierre global (tras las 3 olas revisadas por Opus)

```bash
ruff check app tests tools && ruff format --check app tests tools
PYTHONPATH=. uv run --frozen --python 3.12 python -m pytest -q tests/test_temporada01_*.py tests/test_architecture.py
pre-commit run --all-files
graphify update .
```
