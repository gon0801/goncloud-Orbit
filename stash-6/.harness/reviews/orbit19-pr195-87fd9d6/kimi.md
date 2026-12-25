# REQUEST_CHANGES — Revisión independiente PR195 ORBIT19 (fase B, correcciones de cross-review)

**Alcance:** `87fd9d6` (HEAD) contra `58576e4` (base). Revisados solo los commits ORBIT19 del PR: `app/ads/reports.py`, `app/disponibilidad.py`, `app/evaluacion_catalogo.py`, `app/fabrica_web.py`, `app/static/js/fabrica.js` y sus tests. **Excluidos** del análisis los briefs históricos y artefactos `.saikit` que entraron al PR por accidente (fuera del plan). Contratos verificados: `plans/catalogo-campanas-01.md`, `docs/evidencia/orbit-19/0.4/politica-comparacion.md` y el spec delta. No tomé los informes de rondas anteriores como prueba; todo hallazgo de abajo se verificó contra el código del SHA indicado.

**Contexto de verificación:** CI 34170324515 ya corrida sobre este SHA (1571 passed, Ruff/pre-commit verde) — no la repetí. Mis reproducciones fueron puras (sin DB, sin escritura).

El núcleo del PR es correcto: el envenenamiento de claves es adhesivo y orden-independiente (verificado en ambos órdenes del gzip), la moneda Ads del perfil está bien sellada (`Plataforma = Literal` en `app/api_fabrica.py:37` hace inalcanzable el `KeyError` en `app/fabrica_web.py:362`), el cero-vs-NULL de disponibilidad cumple la regla 3 y AC8, y el objetivo manual/derivado del comparador ahora viaja con el preview vigente y se invalida al descartarlo. Un solo hallazgo P2 de auditoría y dos P3.

## Hallazgos

### P2 — Contabilidad de ingesta descuadra cuando el veneno remueve una fila ya planeada

**Archivo:** `app/ads/reports.py:1136-1157` (`_envenenar_clave_producto`), llamadas en `:1247`, `:1265`, `:1289`.

El módulo vende explícitamente el invariante "rows_written + rows_skipped == filas" (docstrings en `:185`, `:931-932`, `:1033`, y en `ingest_productos` "sin pérdida silenciosa"). El espejo de términos lo mantiene compensando el skip al remover la previa (`:1042` suma `"fila sin ninguna metrica"`). La nueva función de envenenado remueve la `_FilaProducto` previa de `plan` sin contabilizarla: la fila válida desaparece del plan y de los skips a la vez.

**Escenario concreto:** gzip con dos campañas del mismo (ASIN, SKU, fecha): campaña A trae `cost=5` (válida), campaña B trae `cost="abc"`. Resultado: `plan=[]` (correcto, el subtotal parcial no se publica — el contrato 0.4 §4.1 se cumple), pero `rows_written=0`, `rows_skipped=1`, `filas=2` en `ingest_run`. El registro de auditoría de la corrida queda descuadrado exactamente en los lotes que esta PR introduce.

**Evidencia (reproducción pura sobre este SHA, stubs de `psycopg`/`httpx`, sin escritura):**

```
plan: []
skips: {'fila de productos con metrica no numerica o fraccionaria': 1}
written=0 rows_skipped=1 filas=2 -> cuadra=False
control fusion cuadra: True {'fila agregada por clave duplicada en el reporte': 1}
```

**Sugerencia mínima:** pasar `skips` a `_envenenar_clave_producto` y, cuando `previa is not None`, contar `skips["fila de clave envenenada (subtotal parcial)"] += 1` (mismo vocabulario cerrado ya usado en `:1319`). Queda cuadrado con una línea; los tests nuevos de `tests/test_ads_producto_ingesta.py` no pinchan el total y seguirían pasando.

### P3 — Doble GET al comparador al tipear el ACoS manual con preview vigente

**Archivo:** `app/static/js/fabrica.js:710-724`.

`objetivo-acos` vive dentro de `form#fabrica-plan` (`app/templates/fabrica.html:13-96`), así que cada tecla dispara dos debounces independientes que llaman `cargarComparador`: el `input` del formulario → `invalidar()` → `temporizadorInvalidacion` (`:130-131`) y el listener propio → `temporizadorObjetivo` (`:717-719`). Ambos expiran a ~400 ms y disparan dos GET casi idénticos. Lo mismo ocurre al cambiar `objetivo-origen` con preview: `actualizarObjetivoManual()` → `invalidar()` agenda el debounce y el handler vuelve a llamar `cargarComparador()` en seco (`:721-724`). El comentario de `:128` ("la consulta va una sola vez") no se cumple para este campo. Impacto limitado: solo GET idempotente, sin escrituras (AC10 intacto), pero ruido de red y una contradicción con el comentario. Sugerencia mínima: unificar en un solo timer o que el listener propio no reprograme cuando el formulario ya lo hará.

### P3 — "Varia por publicacion" puede ser falso positivo con strings crudos

**Archivo:** `app/static/js/fabrica.js:314-331`.

`valorUnicoMargen`/`ventanaMargen` comparan strings tal cual vienen del payload (`_monto_o_texto` = `str(Decimal)`, `app/fabrica_web.py:222-223`). Dos coberturas numéricamente iguales con escala distinta (p. ej. `"1"` y `"1.0000"`) se mostrarían como "Varia por publicacion: 1; 1.0000" sin variar realmente. Baja probabilidad (misma vista y cálculo para todo el catálogo de una plataforma), presentación pura. Se acepta como observación; si se toca, normalizar con `Number()` antes del `Set`.

## Limpio en lo demás (verificado explícitamente)

- **Envenenamiento orden-independiente:** valida → invalida e invalida → valida descartan la clave en ambos órdenes; reobservaciones posteriores no resucitan el subtotal parcial (`app/ads/reports.py:1317-1321`).
- **Moneda Ads:** el perfil manda (MXN/USD) y la economía conserva la suya; fallback `moneda_ads or economia.moneda` solo para llamadores viejos; el mapa es el alias sellado `fp.MONEDA_POR_PLATAFORMA` (única fuente, regla 2).
- **Cero vs NULL:** FBA=0 + FBM=NULL ahora es `desconocido`, no `cero` (regla 3, AC8); las tres fuentes de observación se integran en `tests/test_disponibilidad.py:266-271` y los estados siguen sin bloquear selección.
- **Objetivo del comparador:** manual del formulario y derivado `margen_medido` del preview v2 viajan a `/evaluacion`; al invalidar el preview la etiqueta derivada se descarta (no se conserva objetivo obsoleto); las respuestas en vuelo se descartan por `versionComparador`.
- **Ficha de margen:** ventana/cobertura/actualización se declaran por publicación y se dice "Varia por publicacion" en vez de inventar un valor único.

## Incertidumbres y limitaciones

- Stock de disponibilidad sigue siendo **carga manual declarada** (snapshot/tool); no hay fuente viva automática verificada más allá de lo declarado en B.3.
- **Featured Offer permanece `sin_verificar`** (ampliación abierta); la UI lo declara como tal y no bloquea comparación ni selección.
- Este PR **aún no está integrado ni desplegado**; este dictamen no es cierre productivo (eso corresponde a B.6: deploy, smoke productivo y conciliación externa viva).
- No corrí pytest completo ni lint (CI ya verde sobre este SHA, 1571 passed); mi repro de contabilidad fue pura con stubs, sin DB.
- Los tests JS nuevos (`tests/test_ui_fabrica.py`) ejecutan el `fabrica.js` real en Node con DOM simulado; no verifiqué navegador real en esta revisión.

**Resumen:** un P2 de auditoría de una línea (descuadre `rows_written + rows_skipped == filas` en las rutas de veneno nuevas) y dos P3 cosméticos/de red. Nada que contradiga el contrato 0.4 ni publique subtotales parciales; los corregidos de rondas anteriores sí quedaron bien cerrados en este SHA.
