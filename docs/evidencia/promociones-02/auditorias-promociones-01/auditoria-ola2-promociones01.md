# Auditoría del conjunto — PROMOCIONES 01, Ola 2 (P2 + P3)

- **Veredicto:** **APROBADO para desplegar.** No hay P0/P1.
- **Alcance:** `git diff 020cefa3..6fb8b72b` (cierre de la Ola 1 → `master` con PR #855 P2 y PR #856 P3). Son 38 archivos y +3824/−69 líneas.
- **HEAD auditado:** `6fb8b72bb011c87c5938845f30c8f9b62e03ed20`. Es el merge de #856 y coincide con `origin/master`.
- **Auditor:** Claude Opus 5.5, distinto del implementador. Lectura estática del diff contra el diseño v7, el plan y AGENTS.md, más 3 lecturas de solo lectura en producción (`lee_prod.sh`, rol `orbit_read`, `read_only`).
- **Fecha:** 2026-12-05 ~08:00 UTC (2026-12-05 00:00 PT).

---

## 1. Qué se comprobó y quedó bien

### Interacciones P2 ↔ P3
- **`app/etiquetas.py`:** P2 suma el motivo `en_promocion` (+1) y P3 las fuentes `promos_meli`, `promos_amazon_mx` y `promos_amazon_us` (+3). El techo de `tests/test_architecture.py` queda en 1119, igual al tamaño real (1119 líneas), con el comentario del precedente.
- **`app/meli/client.py`:** `get()` y `_request()` no cambian.
  - `get_lista` es solo GET. Su ruta está fijada por regex (`^/seller-promotions/items/MLM\d+$`) y usa `prohibir_query=True`.
  - Exige que la respuesta sea una lista de objetos y deja `ultimo_estado` y `ultimo_retry_after` (con `parse_retry_after_finito`).
  - El candado `tests/test_arq_precio_m.py` suma solo `get_lista` a los métodos permitidos.
- **`app/meli/precio_mercado.py`:** `en_promocion` sale de `precio_original_estado ∈ {con_original, ilegible}` del catálogo del día. `estado_vivo` (GET del item) marca promoción si llega `original_price`, y si es ilegible frena (fail-closed).
- **`app/spapi/precio_mercado.py`:**
  - `en_promocion` sale de `descuento_estado ∈ {vigente_o_futuro, ilegible}` de la lectura de Listings del día (cualquier miembro).
  - `estado_vivo` suma un GET de Listings con su propio `CuboTasa` (5/s), sin tocar el de Pricing, y `cli.py` no cambia.
  - Cualquier fallo de esa lectura da `PrecioVivoAusente`, que termina en `sin_precio_vivo`, igual que hoy.
  - Escribe y lee el mismo SKU (`miembros[0].seller_sku`) y el mismo `our_price.value_with_tax`.
- **Pureza de `app/promos/modelo.py`:** la vigila un candado AST nuevo que caza IO y lecturas del reloj. Tiene su prueba de «muerde».

### Motor de precios P2 (diseño, sección 7, fila por fila)
- **`_decidir_lectura`:** con `en_promocion` da `no_evaluado(en_promocion)` después de resolver el modo y antes de cotizar. Sigue el mismo camino que `lectura_error` (entrada `None`, canal `None`).
  - `precio_decision.motivo` no tiene CHECK de lista en la base (solo «no vacío»), así que no hace falta migración.
- **`_SQL_MEDIR_PREVIA`** excluye esas decisiones de la línea base, y `_avisar_grupos_precio` no las avisa.
- **`_ejecutar_cas`:** llama a `estado_vivo` antes de comparar y antes del INSERT. Con `en_promocion` devuelve `saltado("en_promocion")`: no crea fila, no mueve el cortacircuito y no activa `freno_por_error`.
- **`cerrar_huerfanas`** compara contra `precio_lista or precio`. La precedencia del ternario es correcta.
- **`cerrar_por_observacion`:**
  - Compara contra `lista_obs`, nunca con un O entre lista y venta.
  - En Amazon, sin lectura de Listings en la ventana del cambio, no marca `no_confirmado`.
  - Por lo demás es equivalente a la versión anterior (verificado contra `020cefa3`).
- **`reversas._revertir_una`** confirma el original contra el precio de lista. Después `_ejecutar_cas` devuelve `saltado("en_promocion")` (diseño 11.1).
- **`precio_vivo`:** no queda ningún llamador en `app/` ni `tools/`. `construir_cuerpo_parche` no cambia.

### P3: migración 0109, ingesta y vista
- **`promo_observacion`:**
  - Append-only real: `prohibir_mutacion` en `BEFORE UPDATE OR DELETE` y en `BEFORE TRUNCATE`.
  - Montos `money_amount` con un CHECK de moneda según la plataforma.
  - Un `UNIQUE` por corrida que incluye `fuente`, y un CHECK de `precio_promo` solo en ofertas vivas.
- **Permisos:**
  - `app_ingest` tiene SELECT e INSERT (más la secuencia). `app_decide` y `app_read` solo SELECT.
  - Un bloque `DO` verifica privilegios positivos y negativos.
  - Los roles LOGIN `orbit_*` heredan de los grupos `app_*`. El `ALTER DEFAULT PRIVILEGES` de la 0001 da SELECT a todos, incluido `app_admin`.
  - `app_ingest` puede leer `meli_publicacion_observation` y `listing`.
- **`v_promo_vigente`:** une la última corrida `ok` por fuente una sola vez (`DISTINCT ON`) y filtra `fin >= now()`.
  - `ingest_run.source` no tiene CHECK y `platform` incluye `meli`.
  - Un 401 o una corrida caída no limpian la vista.
- **Índices:** `(ingest_run_id, platform)` para la vista y `(platform, externo)`.
- **Reversa:** se niega con filas (`restrict_violation`) y después verifica que no quede nada.
- **Cabecera `sonda-aplicada`:** tiene la misma forma que la de la 0106 ya desplegada (`to_regclass IS NOT NULL AND … has_table_privilege(…)`, con corte del AND). No trae BEGIN/COMMIT propio, como exige `comun.sh`.
- **`app/promos/meli.py`** sigue la matriz de fallos:
  - 401/403 son fatales sin reintento. Los 429/5xx agotados en las lecturas 1 y 2 son fatales.
  - Un 404/400 aislado de la lectura 3 va a `rows_skipped`. Más de 5 fallos seguidos o más del 20 % da fatal.
  - Un contrato roto es fatal. Primero corre la red y después una sola transacción corta con el sello. Un fallo deja `ok=false` sin filas.
- **`__main__.py`:** sin `ORBIT_DSN_INGEST` sale con código 2 (fail-closed).
- **La lectura 2** sin filtro `status` es exactamente la llamada que hizo la sonda real `extraer.sh` (las 99 filas medidas).

### Despliegue
- **Cron:** `58 12 * * *`, con `cron-avisa`, `flock -n -E 75 /tmp/promos-meli.lock` y `# job_key=promos:meli` en la línea anterior. Su log va a `promos.log`.
  - `desplegar.sh`, en el paso 5b, instala el bloque canónico con respaldo.
  - No existe un registro de `job_key` en la app que haya que actualizar.
- **`comun.sh`:** las dos guardas de procesos vivos (`grep -cE 'app\.(cli|promos)'`) evitan recrear el contenedor con una ingesta en curso.
- **`p2.sh` es 100 % solo lectura:** `psql -U orbit_read`, solo SELECT. No dispara el motor ni llama a ninguna API.
- **`p3.sh` es 100 % solo lectura:**
  - Usa `psql -U orbit_read`. En el contenedor, `ORBIT_DSN_READ` más `ClienteMeli` (solo GET) y `LectorMeli.leer`, que no toca la base.
  - No llama a `ingesta_promos`, no llama a Amazon y no escribe archivos.
  - Su `dsn_red` (127.0.0.1 → `orbit-db-1`) es el mismo patrón que ya pasó en producción con `p1.sh` en la Ola 1.
- **Ningún método de escritura nuevo:** el diff de Ola 2 no añade PUT, POST, PATCH ni DELETE en `app/`, `tools/` ni `docs/evidencia/`.
- **`verify/*` pasa de 103 a 110 tablas:** está justificado en el commit (el 103 estaba desfasado), y `test_schema_docs.py` lo compara contra una base migrada desde cero.

### Lecturas de producción (solo lectura, 2026-12-05 ~08:00 UTC)

| Comprobación | Resultado |
|---|---|
| `our_price` (Listings) contra el precio propio de Pricing | amazon_mx **249/249 iguales**; amazon_us **127/127 iguales**; 0 distintos |
| SKUs de Amazon `vigente_o_futuro` o `ilegible` | **0** en MX y US |
| Catálogo MeLi de las últimas 30 h | 74 publicaciones, **0** `con_original`/`ilegible`, 0 con estado nulo |
| `precio_cambio` aplicados abiertos (`enviado`/`pendiente`/`error` sin confirmar) | **0** |
| Modo del motor (`config_version` 79) | `precio_modo_global = shadow` (universos en `live`) |

**Conclusión:** el cambio de P2 de comparar contra el precio de lista no altera nada hoy (lista = Pricing en el 100 % de los SKUs). No hay cambios abiertos que los cierres nuevos puedan tocar, y el motor en `shadow` no ejecuta las rutas de escritura (`estado_vivo` solo corre al escribir, revertir o cerrar huérfanas).

### Proceso
- El repo no tiene CI de pruebas (solo `reconcile`, en verde). Las dos PR traen la salida real de las pruebas pegada:
  - #855: 12 passed en `test_promociones01_p2_motor`.
  - #856: 177/193 passed. Los únicos fallos son previos de `master` y se reprodujeron en `9a735a83`.
- Las dos tienen aprobación del revisor sin P0/P1 sobre su head final: #855 `50daf7ae` y #856 `172e960a` (ronda 2).

---

## 2. Condiciones de despliegue (operativas; seguirlas, no son defectos de código)

1. **Marcha atrás solo de código, nunca `rollback.sh`.**
   - En cuanto la ingesta del despliegue escriba la primera fila de `promo_observacion`, la reversa 0109 se niega. `rollback.sh` dejaría `ESTADO=rollback_incompleto` y bloquearía todo `desplegar.sh` posterior.
   - Es la misma trampa que ya documenta `ola1-p1.md` para la 0108, que hoy también tiene filas.
   - Si `p2.sh` o `p3.sh` fallan: `git revert` del PR y después `desplegar.sh`. Las migraciones se quedan aplicadas.
2. **`p2.sh` tiene que evaluar la primera corrida principal posterior al despliegue.**
   - Por defecto toma el día UTC en curso (`p2.sh:36,70`) y no comprueba que `iniciada_at` sea posterior al despliegue.
   - Si el despliegue termina antes de las 13:10 UTC del 2026-12-05, basta con correrlo después de que cierre esa corrida.
   - Si se atrasa más allá de las 13:10 UTC, hay que pasar `P2_FECHA=2026-12-06`. Si no, valida una corrida del código viejo y da un falso verde.
3. **`p2.sh`, criterio 2 (0 `en_promocion`):** supone que no hay promociones, como hoy. Si David acepta una promoción en MeLi o pone un precio rebajado en Amazon antes de la corrida, un conteo mayor que 0 es el comportamiento correcto del motor. En ese caso, cotejarlo con `v_promo_vigente` y el catálogo antes de declarar fallo.

---

## 3. Notas P2 (no bloquean; van a seguimiento)

| # | Dónde | Qué | Por qué no es P0/P1 |
|---|---|---|---|
| 1 | `app/promos/store.py:39-40,114` | `ON CONFLICT DO NOTHING` absorbe duplicados sin sumarlos a `rows_skipped` con motivo, y el comentario de `ingest_run` (reglas 3/10) pide contarlos. Además, dos `PRICE_DISCOUNT` del mismo item sin `ref_id` (uno vigente y otro programado) colapsarían en una fila y la segunda se perdería sin rastro. | Solo pasa con páginas solapadas o con dos descuentos propios a la vez en un item. No mueve dinero; el motor no lee esta tabla. |
| 2 | `app/meli/client.py:212-216` + `app/promos/meli.py:288` | `get_lista` rechaza una ruta fuera de contrato antes de limpiar `ultimo_estado`. `LectorMeli._lista` lee el estado viejo (200 de la llamada anterior), lo clasifica como «contrato roto» y la corrida entera queda fatal, en vez de ir a `rows_skipped`. | Solo con un `item_id` que no sea `MLM\d+` en el catálogo (hoy todos lo son). Falla en cerrado (`ok=false`, sin filas). |
| 3 | `p3.sh:98` | El piso de llamadas `activas + 5` daría falso rojo si MeLi lista 2 promociones o menos en una sola página (llamadas = activas + 1 + 1 + n). | Hoy hay 4 promociones más la paginación de DEAL, así que queda en activas + 7 a 10. Falla en cerrado. |
| 4 | `p3.sh:158` | La relectura cuenta todas las ofertas, pero la vista filtra `fin >= now()`. Una promoción con `fin` pasado que la lectura 1 siga devolviendo produciría una discrepancia. | Falla en cerrado; no se espera hoy. |
| 5 | `p2.sh` (cabecera) | Cambia el criterio del plan «±10 % por `resultado`» por «±10 % del total», y deja el desglose como evidencia. | Está razonado con la serie real (`no_evaluado` varía de 0 a 38). Desviación documentada, no grave. |
| 6 | `app/meli/precio_mercado.py:404,461` | Con `precio_original_estado = ilegible`, `observado` no da `precio_lista` y el cierre compara contra el precio de venta. Un cambio `enviado` podría sellarse `no_confirmado`. | Exige un cambio vivo y una lectura ilegible a la vez (2 condiciones). Hoy hay 0 ilegibles y el motor está en `shadow`. |
| 7 | `app/spapi/precio_mercado.py:386` | Si la ingesta de Listings del día no corrió, `insumos` da `en_promocion = False` (fail-open al decidir). | `estado_vivo` relee Listings antes de escribir y salta. Exige ingesta caída y promoción vigente a la vez. |
| 8 | Diseño, sección 7 (asimetría) | En MeLi, una promoción programada (`pending`) no cuenta como `en_promocion` hasta que arranca (solo `original_price`). En Amazon sí cuentan las ventanas programadas. | No afecta la Ola 2 (sin escrituras). Conviene revisarlo antes de S5/P6, que aceptan promociones. |
| 9 | Diseño, sección 6.4 | El texto dice que la lectura 2 lee 3 estados. El código no filtra por estado, igual que la sonda real. | Es una diferencia de redacción; el comportamiento está medido. |
| 10 | Previo a Ola 2 | `test_arq_precio_m::test_put_solo_en_write_client` falla en `master` (los PUT están en `app/ads/write.py`). | Previo y fuera del alcance. Ola 2 no añade ningún método de escritura. |
