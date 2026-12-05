# Plan de implementación: PROMOCIONES 01 (promociones de Mercado Libre y Amazon)

- **Diseño aprobado:** [docs/superpowers/specs/2026-12-04-promociones-01-design.md](../specs/2026-12-04-promociones-01-design.md) (v7). Manda el diseño: este plan lo parte en PRs y no repite su razonamiento.
  - Si un número o una regla del plan no coincide con el diseño, gana el diseño y el plan se corrige.
  - Este PR precisa el diseño en tres puntos de `promo_accion` (sección 8): el estado `superada`, los dos índices con el caso de la huérfana, y el cierre por observación de la última acción efectiva. También cambia el comando de ingesta a `python -m app.promos ingest`, porque `app/cli.py` está en su tope.
- **Veredicto del plan:** **Gemini 4 Neon XHigh: APROBADO** en la ronda 3, sin P0/P1 (sección «Revisión» al final; las tres rondas están en `docs/evidencia/promociones-01/revisiones/plan-neon-ronda-*.md`).
- **Base verificada (2026-12-04):** `origin/master` `6f78594c`.
  - Última migración: `0107_meli_campanas_01.sql`. Este plan usa la 0108, la 0109 y la 0110.
  - Techos exactos en `tests/test_architecture.py`: `app/etiquetas.py` 1115, `app/config_write.py` 948 y `app/api_write.py` 912.
  - `app/cli.py` tiene 900 líneas, igual a `MAX_LINEAS_MODULO`, y no está en la lista de techos: **no se toca**.
  - El esquema tiene 103 tablas base: `verify/Doctor.md:23` y `verify/Launch.md`, que vigila `tests/test_schema_docs.py`.
  - Hoy no hay ninguna promoción activa en Mercado Libre ni ningún precio rebajado vigente en Amazon (`sonda.out.txt`, `listings_descuentos.out.txt`). El motor de precios corre en `shadow` global en las 3 plataformas.

## Qué cambia

Orbit muestra todas las promociones de Mercado Libre y de Amazon con lo que cuesta cada una, y simula descuentos. Después aplica, con el clic de David, la aceptación o salida de promociones de Mercado Libre y el precio rebajado con fechas de Amazon. Antes de todo eso, el motor de precios deja de chocar con las promociones.

## Decisiones cerradas por David (2026-12-04)

1. Umbral de «te cuesta poco»: **10 %** de venta extra necesaria.
2. La v2 se aplica **desde Orbit**: Mercado Libre (aceptar y salir) y Amazon (poner y quitar precio rebajado). Los cupones y ofertas de Amazon siguen en Seller Central, porque no hay API.
3. **Sin avisos por Telegram.**
4. Cargo de un cupón de Amazon en el simulador: lo captura David hasta que exista uno real legible por la API.

## PRs en orden de aterrizaje y dependencias

| PR | Bloque del diseño | Qué | Depende de | Ola | Toca la interacción |
|---|---|---|---|---|---|
| **P1** | 0 (datos) | Migración 0108: `precio_original` en el catálogo de MeLi; `our_price` y ventanas de `discounted_price` en Listings | — | 1 | No |
| **P2** | 0 (motor) | El motor de precios usa esos datos | P1 desplegado y con sus ingestas corridas | 2 | No |
| **P3** | 1 | `app/promos/`: modelo, migración 0109, ingesta de MeLi, vista y cron | P1 desplegado | 2 | No |
| **P4** | 2 | Ingesta de Amazon: Promotions API y proyección de Listings | P3 integrado | 3 | No |
| **P5** | 3 | Lector de cuentas, evaluador, pantalla `promociones` y simulador | P3 y P4 integrados | 3 | Sí (pantalla nueva) |
| **S5** | 5 | Sonda de sellado de MeLi: aceptar y salir de un DEAL en 1 publicación | P2 y P5 desplegados | 4 | No (sonda con permiso del plan) |
| **P6** | 6 | `MeliPromoWriteClient`, migración 0110 (`promo_accion`), modos y botones de MeLi | S5 sellada | 4 | Sí (botones que escriben) |
| **S7** | 7 | Sonda de Amazon: `merge` de ventana futura, `replace` del motor encima, `merge` con `null` | P1 y P2 desplegados | 5 | No (sonda con permiso del plan) |
| **P7** | 7 | Escritura del precio rebajado de Amazon con botones | S7 sellada y P6 integrado (reutiliza `promo_accion`) | 5 | Sí (botones que escriben) |

Grafo:
- P1 → (P2 ∥ P3). P2 y P3 son independientes entre sí y salen de `master` después de P1.
- P3 → P4 → P5. P2 y P5 → S5 → P6.
- P1 y P2 → S7. S7 y P6 → P7.
- P2 tiene que estar desplegado antes de cualquier escritura real (S5, S7, P6 y P7). Si no, aceptar una promoción real expone al motor a C2-C5.

Una ola se despliega completa y pasa sus scripts de comprobación antes de integrar la siguiente. No hay esperas por horario: las ingestas de solo lectura se disparan en el mismo despliegue. Solo el motor de precios se comprueba en su corrida siguiente, porque dispararlo a mano agrega una corrida de un job que mueve dinero.

## Reglas de AGENTS.md que este plan fija por escrito

- **Regla 1 (un dueño):**
  - El precio de lista (`our_price`, `price`) es del motor de precios.
  - El descuento temporal (`discounted_price`, promociones de MeLi) es de `app/promos/`.
  - `componentes` de S4 sigue con un solo dueño, `app/estimacion_reader.py`.
  - `precio_vivo` se reemplaza por `estado_vivo` en todos sus llamadores (`cambios.py`, `reversas.py`, `tools/precio_sonda.py`) y se borra del puerto en el mismo PR (P2).
- **Regla 2 y 3:** la ganancia por pieza es la cuenta S4 escalada (diseño 6.2). Un faltante da `sin_datos` con su motivo, nunca un valor inventado.
  - Los motivos de `sin_datos` viven en `app/promos/evaluacion.py`.
  - `leer_cuentas_para_promos` devuelve la fila cruda (estado, `observed_at`, montos) y **no** emite motivos. Así no toca el candado AST de `MOTIVOS_ESTIMACION` (`tests/test_precio02_contratos.py:374-462`).
- **Regla 4:**
  - Todo monto nuevo es `money_amount` con su `currency`. En Python es `Decimal`, nunca `float`.
  - El JSON de Listings se parsea con `parse_float=Decimal`: `llamar_json_spapi` (`app/spapi/_ingesta.py:149`) gana un parámetro `parse_float` cuyo valor por defecto deja el comportamiento actual, y solo Listings pasa `Decimal`.
  - `app/promos/` no define un diccionario literal plataforma → moneda: lo prohíbe `test_una_sola_fuente_de_moneda_por_plataforma` (`tests/test_architecture.py:955`). La moneda sale de la fuente existente, y `meli` es siempre MXN por el tipo de la plataforma.
- **Regla 5:** `promo_observacion` y `promo_accion` llevan `prohibir_mutacion` donde aplique y `BEFORE TRUNCATE`.
- **Regla 7:** «Salir» existe y está probado antes de que «Aplicar» pueda encenderse. P6 y P7 se integran con el modo `off`; el encendido es un paso propio, con su CLI y su script.
- **Regla 8:** cada invariante nuevo se confirma con su `SELECT` o GET de solo lectura, pegado en el PR. `docs/evidencia/promociones-01/extraer.sh` y `listings_descuentos.sh` ya cubren las formas de MeLi, Promotions API y Listings.
- **Regla 9:** cada prueba de regresión falla primero contra `master`, y esa salida va en el PR.
- **Pruebas solo donde cuesta caro:** dinero, datos de producción y escrituras a plataformas (P1, P2, P3, P6, P7). La pantalla se comprueba manejándola.
- **Techos de tamaño:**
  - `app/etiquetas.py` crece en P2 (`en_promocion`), P3 (las fuentes `promos_meli`, `promos_amazon_mx` y `promos_amazon_us`), P5 (vocabularios de la pantalla) y P6/P7 (estados de `promo_accion`). Cada PR sube el techo exactamente lo agregado, con el comentario del precedente («PROMOCIONES 01 Pn: … +N exacto sobre X»).
  - P6 hace lo mismo en `app/config_write.py`.
  - `app/api_write.py` **no crece**: las rutas nuevas van en `app/api_promos.py` y `app/api_promos_write.py`, que importan `exige_token` y `ConexionEscritura`.
  - `app/cli.py` **no crece**: la entrada es `python -m app.promos …` (`app/promos/__main__.py`), igual que el cron de `python -m app.meli.catalogo`.
  - Los módulos nuevos tienen hasta 900 líneas.
- **Candados que el plan cambia a propósito:**
  - `tests/test_arq_precio_m.py` hoy solo vigila PUT y a `app.meli.write_client`. P6 **agrega** candados nuevos: POST y DELETE hacia MeLi solo en `app/meli/promo_write_client.py`, y su único importador `app/promos/acciones.py`.
  - P7 suma su importador a `PERMITIDOS_IMPORTAR_SPAPI_WRITE` (`tests/test_architecture.py:1559`), con razón escrita.
- **Pruebas de base con lista de migraciones:** toda suite que lee una tabla tocada por la 0108, la 0109 o la 0110 y arma su lista de migraciones a mano (`ORDEN`, `ORDEN_M1`, `ORDEN59`…) suma la migración nueva en el PR que la crea. P1 y P2 nombran las conocidas. El implementador las busca con `rg -l "0054_precio02_base|0035_spapi_listings" tests`.

## Comandos de comprobación (los mismos en todos los PRs)

- Pruebas: `uv run --frozen python -m pytest -q`, en Linux (memoria: las pruebas de Orbit en la Mac fallan en falso). Los fallos que ya estaban se anotan comparando contra `master` en el mismo entorno.
- Estilo: `ruff check app tests tools` limpio.
- Grafo: `graphify update .` después de tocar código.
- Lecturas de producción: `ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X'`.
- Despliegue: `tools/despliegue/desplegar.sh` y `tools/despliegue/checklist.sh`. Las migraciones van con el procedimiento sellado de `docs/DEPLOY.md`.
- **Dos clases de comprobación, nunca mezcladas:**
  - `orbit-verify` (`.cursor/skills/verify-orbit/helpers/orbit-verify`): local, sobre una base desechable con datos sembrados. Va dentro del PR.
  - `docs/evidencia/promociones-01/despliegue/<pr>.sh`: solo lectura contra producción. Lo corre el despliegue de su ola y su salida queda en el repo.
  - Ningún paso pide algo «después del despliegue» fuera de ese script (memoria `encargo-cierra-en-desplegado`).

## Marcha atrás

`tools/despliegue/rollback.sh` corre la reversa de toda migración aplicada por el despliegue y exige que su sonda vuelva a `f` (`tools/despliegue/comun.sh:384-406`). Una reversa que se niega porque ya hay datos deja `ESTADO=rollback_incompleto` y bloquea el siguiente `desplegar.sh`. Por eso:

- **Antes de que el job nuevo escriba su primera fila:** `rollback.sh` (código + reversa).
- **Después:** solo código. `git revert` del PR y `desplegar.sh`; la migración se queda aplicada. Las columnas y tablas nuevas son compatibles con el código anterior, que no las lee.
- Las reversas de 0108, 0109 y 0110 se niegan a correr si hay filas (o columnas con datos), con un mensaje claro, como la reversa de la 0107.

---

## P1. Migración 0108: precio de lista y precio rebajado en las observaciones

lane: codigo
despliegue: tools/despliegue/desplegar.sh (con la migración 0108)

- [ ] **Depende de:** nada.
- [ ] **Archivos:**
  - `migrations/0108_promociones01_lista.sql` y `migrations/0108_reversa_promociones01_lista.sql`
  - `app/meli/catalogo.py`, `app/spapi/listings.py`, `app/spapi/_ingesta.py` (parámetro `parse_float`)
  - `tests/test_spapi_listings.py` (`ORDEN` + 0108) y `tests/test_precio02_meli_catalogo.py` (`ORDEN_M1` + 0108)
  - `tests/test_promociones01_p1_*.py`
  - `docs/evidencia/promociones-01/despliegue/p1.sh`
- [ ] **El cambio:** el DDL de la sección 7 del diseño, tal cual.
  - El catálogo de MeLi guarda `original_price` en `precio_original` y su estado (`ninguno`, `con_original` o `ilegible`).
  - Listings pide `includedData=summaries,attributes` y parsea con `parse_float=Decimal`. Guarda `our_price` con moneda, las ventanas de `discounted_price` de la entrada `ALL` del mercado y `descuento_estado` (`ninguno`, `solo_vencidos`, `vigente_o_futuro` o `ilegible`).
  - Si `attributes` no se puede leer, la fila se escribe igual, con `ilegible`.
- [ ] **El resultado que se ve:** las filas nuevas de las dos observaciones traen las columnas llenas.
- [ ] **Unitarias** (datos de producción, regla 9):
  - El parser de ventanas con las formas reales: una sola entrada `ALL`; `ALL` + `B2B`; una ventana vencida; una futura; sin `end_at`; un `value_with_tax` ilegible.
  - Los montos llegan como `Decimal`.
  - La reversa vuelve atrás sin datos y se niega con datos.
  - Una fila con `precio_original` y sin moneda se rechaza.
- [ ] **En vivo:** en el despliegue, después de la migración, se disparan las dos ingestas de solo lectura:
  - `docker exec orbit-app-1 python -m app.cli ingest spapi_listings --platform amazon_mx`, y lo mismo con `amazon_us` (es el comando de `spapi-diario.sh`).
  - `docker exec orbit-app-1 python -m app.meli.catalogo`.

  Después corre `despliegue/p1.sh`, que **no** corre `extraer.sh` ni `listings_descuentos.sh` (sobrescriben salidas versionadas). Pasa si:
  - en las filas escritas por esas corridas: 0 `ilegible` y `precio_original_estado` no nulo;
  - `our_price` está lleno en todo SKU con `summaries[0].status` comprable. Antes de fijar este predicado, el implementador confirma en el PR, con un GET de solo lectura (regla 8), qué estados traen `our_price`, y el predicado usa exactamente esos;
  - el conteo **por SKU** de `descuento_estado` en la entrada `ALL` cuadra con una consulta puntual de solo lectura hecha por el mismo script, en memoria y sin escribir archivos.
- [ ] **Rendimiento:** duración de la corrida de `spapi_listings` (`ingest_run.finished_at - started_at`), **por plataforma**.
  - Línea base: la mediana de las 7 corridas `ok` anteriores de esa plataforma.
  - Falla si sube más de 20 %.

## P2. El motor de precios aprende «precio de lista y precio de venta»

lane: codigo
despliegue: tools/despliegue/desplegar.sh

- [ ] **Depende de:** P1 desplegado, con sus ingestas del despliegue escritas.
- [ ] **Archivos:**
  - `app/precio/puerto.py`, `tipos.py`, `corrida.py`, `cambios.py`, `reversas.py`, `compuerta_io.py`
  - `app/precio_mercado_base.py`, `app/precio_avisos.py`, `app/etiquetas.py`
  - `app/meli/precio_mercado.py`, `app/spapi/precio_mercado.py`, `tools/precio_sonda.py`
  - `tests/test_precio02_contratos.py`: `en_promocion` en el conjunto `propios` y `estado_vivo` en lugar de `precio_vivo` en `Mercado`.
  - `tests/test_architecture.py`: techo de `etiquetas.py`.
  - Suites de base que leen las columnas de la 0108 y suman la migración a su lista: `tests/test_precio_corrida.py` (`ORDEN59`), `test_precio02_mercado.py`, `test_precio02_mercado_meli.py`, `test_precio_write.py`, `test_precio_pantalla.py`, más las que encuentre el `rg`.
  - Imitaciones de `precio_vivo`, que pasan a `estado_vivo`:
    - `tests/test_precio_sonda.py` (`_MercadoSondaFalso`; solo carga `0001`, así que el `rg` no la encuentra);
    - las redes falsas de `MercadoAmazon` en las suites de arriba, que ahora también responden el GET de Listings de `estado_vivo`.
    - El implementador las busca además con `rg -l "precio_vivo" tests tools`.
  - `tests/test_promociones01_p2_*.py` y `docs/evidencia/promociones-01/despliegue/p2.sh`
- [ ] **El cambio:** la tabla de la sección 7 del diseño, fila por fila.
  - La observación del día gana `en_promocion` (se construye en `precio_mercado_base.py` para los dos adaptadores).
  - `_decidir_lectura` produce `no_evaluado(en_promocion)` antes de cotizar. `_SQL_MEDIR_PREVIA` y `_avisar_grupos_precio` lo excluyen.
  - `Mercado.estado_vivo` reemplaza a `precio_vivo` en tres lugares, y `precio_vivo` se borra:
    - `_ejecutar_cas`, antes de comparar y antes del INSERT;
    - `cerrar_huerfanas`;
    - `reversas._revertir_una`, que **confirma** el cambio `enviado` anterior contra `precio_lista or precio` (no se traba en `precio_vivo_distinto`). Después, `_ejecutar_cas` devuelve `saltado("en_promocion")` también para la reversa (`_revertir_fila`): **no se escribe precio sobre una promoción**, ni para revertir (diseño 11.1). Para revertir, primero se sale de la promoción.
  - `MercadoAmazon.__init__` gana `limitador_listings: CuboTasa | None = None`, con su propio cubo a la tasa de Listings. No toca el de Pricing y **no cambia `cli.py`**.
  - `ObservacionPricing.precio_lista`, y los cierres con `lista_obs` (sin O entre los dos precios). En Amazon, `no_confirmado` exige una lectura de Listings dentro de la ventana del cambio.
  - `construir_cuerpo_parche` **no cambia**.
- [ ] **El resultado que se ve:** con promociones activas, el motor no decide ni escribe sobre esas publicaciones, y el resto de la plataforma sigue igual. Hoy, sin promociones, nada cambia.
- [ ] **Unitarias**, por la entrada real (regla 9: cada una falla contra `master`):
  - `correr(...)` con la mitad del catálogo MeLi con `precio_original`: 0 decisiones `subir` o `bajar` en esas, todas `no_evaluado(en_promocion)`; la compuerta sin `movimiento_masivo`; y 0 filas nuevas en `precio_cambio`.
  - `aplicar(...)` con `estado_vivo.en_promocion = True`: `saltado("en_promocion")`, sin fila y con el cortacircuito intacto.
  - `cerrar_por_observacion(...)`:
    - si empieza una promoción entre el cambio y la observación: `confirmado` por precio de lista;
    - si el cambio no se aplicó y la promoción coincide con el precio pedido: **no** confirma.
  - `cerrar_huerfanas(...)` con una promoción activa: compara contra el precio de lista.
  - `revertir_lote(...)` con una promoción activa: confirma el cambio original por precio de lista, y la reversa queda `saltado("en_promocion")`, sin escribir.
  - Amazon con `vigente_o_futuro`, incluida una ventana programada: `no_evaluado(en_promocion)`.
- [ ] **En vivo:** `despliegue/p2.sh`, en la primera corrida programada de cada plataforma después del despliegue. Comprobar ese tick es parte de la prueba, no una espera. Pasa si:
  - la corrida cierra `cerrada`;
  - `count(*) WHERE motivo = 'en_promocion'` da 0;
  - los conteos de `resultado` por plataforma quedan dentro de ±10 % de las 7 corridas principales anteriores (la primera `cerrada` del día con `decisiones > 0`; se excluyen los repasos).
- [ ] **Rendimiento:** duración de esa misma corrida principal (`cerrada_at - iniciada_at`) por plataforma, contra la mediana de las 7 principales anteriores. Falla si sube más de 20 %.

## P3. `app/promos/`: modelo, migración 0109, ingesta de Mercado Libre y vista

lane: codigo
despliegue: tools/despliegue/desplegar.sh (con la migración 0109) + línea nueva en `tools/despliegue/crontab-orbit.txt`

- [ ] **Depende de:** P1 desplegado.
- [ ] **Archivos:**
  - `app/promos/__init__.py`, `modelo.py`, `meli.py`, `store.py`, `__main__.py`
  - `app/meli/client.py` (`get_lista`) y `tests/test_arq_precio_m.py` (métodos permitidos de `ClienteMeli`)
  - `migrations/0109_promociones01.sql` y su reversa
  - `verify/Launch.md` y `verify/Doctor.md`: de 103 a 104 tablas
  - `app/etiquetas.py` (fuentes) y `tests/test_architecture.py` (techo y pureza de `modelo.py`)
  - `tools/despliegue/crontab-orbit.txt`, `tools/despliegue/comun.sh` (la guarda de procesos vivos busca también `app\.promos`) y `docs/DEPLOY.md`
  - `tests/test_promociones01_p3_*.py` y `docs/evidencia/promociones-01/despliegue/p3.sh`
- [ ] **El cambio:**
  - Los tipos de la sección 6.1 del diseño, con el registro `TIPOS`, `es_invitacion` y `clave_oferta`.
  - `promo_observacion` y `v_promo_vigente` de la sección 6.3, sin `promo_aviso` (decisión 3).
  - Las tres lecturas de la sección 6.4, con su tolerancia a fallos.
  - `get_lista`, con su contrato: ruta `^/seller-promotions/items/MLM\d+$`, `prohibir_query`, todos los elementos son objetos, y actualiza `ultimo_estado` y `ultimo_retry_after` con `parse_retry_after_finito`. `get()` sigue igual.
  - **Cron:** `58 12 * * *`, con `cron-avisa`, `flock -n -E 75 /tmp/promos-meli.lock` y `# job_key=promos:meli` en la línea anterior (`tests/test_ingesta_cron.py:207`). Comando: `docker exec orbit-app-1 python -m app.promos ingest --platform meli`.
- [ ] **El resultado que se ve:** una corrida `ok` diaria de `promos_meli`. En `v_promo_vigente`, las promociones del día con sus candidatas.
- [ ] **Unitarias**, por `ingesta_promos(conn, "meli")` con transporte falso armado con respuestas reales de `extraer.sh`:
  - 0 promociones con `paging.total = 0`: queda `ok`.
  - Un 401, y un 429 agotado: `ok = false`, sin filas y sin marcar nada como terminado.
  - Un 404 aislado: va a `rows_skipped`.
  - 6 fallos seguidos: fatal.
  - Un objeto donde va una lista: fatal.
  - Repetir la corrida no duplica.
  - El mismo `ref_id` en las lecturas 2 y 3 se une en una sola oferta.
  - La vista solo toma la última corrida `ok`.
- [ ] **En vivo:** en el despliegue se corre `python -m app.promos ingest --platform meli` en el contenedor `app`. Después, `despliegue/p3.sh` pasa si:
  - la corrida queda `ok`, con `llamadas` entre `activas + 5` y `activas + 30`. `activas` son las publicaciones activas del catálogo; hoy son 71, así que el rango es de 76 a 101. Las llamadas son 1 de la lectura 1, unas 13 de la lectura 2 (4 promociones, 3 estados y la paginación de DEAL) y 71 de la lectura 3;
  - los tipos y conteos de `v_promo_vigente`, por fuente (`por_promocion` y `por_publicacion`), cuadran con una relectura de solo lectura que hace el mismo script con `ClienteMeli` en el contenedor, en memoria, sin escribir archivos y sin llamar a Amazon.
- [ ] **Rendimiento:** duración de la corrida, que es nueva y no tiene línea base. Falla si pasa de 5 minutos: debe terminar antes de las 13:10.

## P4. Ingesta de Amazon: Promotions API y proyección de Listings

lane: codigo
despliegue: tools/despliegue/desplegar.sh + 2 líneas en `tools/despliegue/crontab-orbit.txt`

- [ ] **Depende de:** P3 integrado.
- [ ] **Archivos:**
  - `app/promos/amazon.py`, `app/promos/__main__.py`
  - `app/spapi/client.py` (3 rutas GET en `validar_get`)
  - `tools/despliegue/crontab-orbit.txt` y `docs/DEPLOY.md`
  - `tests/test_promociones01_p4_*.py` y `docs/evidencia/promociones-01/despliegue/p4.sh`
- [ ] **El cambio:** la parte de Amazon de la sección 6.4 del diseño.
  - `searchPromotions` en dos llamadas, más `getPromotion` y `getSelection`.
  - Su propio `CuboTasa` a 0.1 por segundo, y reintento de 5xx y timeout en el adaptador.
  - La proyección `amazon_listings` desde `spapi_listing_estado_observation`, solo si tiene 36 h o menos.
  - **Cron:** después de `spapi-diario.sh`, que corre de 05:00 a cerca de 05:47 UTC, y antes de `ingest:structure` (06:45):
    - `5 6 * * *` con `# job_key=promos:amazon_mx`;
    - `10 6 * * *` con `# job_key=promos:amazon_us`;
    - las dos con `cron-avisa` y `flock`.
- [ ] **El resultado que se ve:** corridas `ok` diarias de `promos_amazon_mx` y `promos_amazon_us`.
- [ ] **Unitarias**, por `ingesta_promos(conn, "amazon_mx")` con transporte falso:
  - 0 resultados: queda `ok`.
  - Un 403: fatal, con el motivo «falta rol».
  - 5xx dos veces y después 200: queda `ok`.
  - Listings de más de 36 h: `ok = false`.
  - Una promoción `RUNNING` sin cambios sigue apareciendo al día siguiente.
- [ ] **En vivo:** en el despliegue se corre la ingesta de MX y de US. Después, `despliegue/p4.sh` pasa si:
  - las dos quedan `ok`;
  - la fuente `amazon_promociones` cuadra con una llamada de `searchPromotions` en el mismo momento (hoy, 0);
  - la fuente `amazon_listings` cuadra con las ventanas `vigente_o_futuro` de `spapi_listing_estado_observation` (hoy, 0).
- [ ] **Rendimiento:** con 0 promociones son 2 llamadas a `searchPromotions`, a 10 s cada una. Falla si tarda más de 2 minutos.

## P5. Lector de cuentas, evaluador, pantalla `promociones` y simulador

lane: codigo
despliegue: tools/despliegue/desplegar.sh

- [ ] **Depende de:** P3 y P4 integrados.
- [ ] **Archivos:**
  - `app/estimacion_reader.py`: `leer_cuentas_para_promos` devuelve la fila cruda, sin motivos.
  - `app/promos/evaluacion.py` (puro) y `app/promos/lectura.py`
  - `app/api_promos.py`, `app/main.py` (montar el router), `app/ui.py` (`templates` y `asset_version`)
  - `app/templates/promociones.html`
  - Menú: `app/templates/base.html` gana la entrada «Promociones» en el grupo «Oportunidades», que pasa de 6 a 7 opciones. Va con `tests/test_ui_navegacion.py:77`.
  - `app/static/js/promociones.js` (el simulador; la CSP prohíbe JS en línea) y `tests/test_ui_assets.py`
  - `app/etiquetas.py` y `tests/test_architecture.py` (techo de etiquetas; pureza de `evaluacion.py`)
  - `.cursor/skills/verify-orbit/helpers/orbit-verify` (`drive-promociones` con su siembra), `tests/test_verify_orbit.py` y `.cursor/skills/verify-orbit/features/promociones.md`
  - `tests/fixtures/promociones01_casos.json`: casos sintéticos versionados, tomados de los casos de `prototipo.out.txt`.
  - `tests/test_promociones01_p5_*.py` y `docs/evidencia/promociones-01/despliegue/p5.sh`
- [ ] **El cambio:**
  - `leer_cuentas_para_promos`: la última fila del escenario sin filtrar por S4, con `fee_variable`, retenciones y `observed_at`.
  - `evaluar` aplica la edad de 48 h y las demás reglas de la sección 6.2, con el umbral de 10 %.
  - La pantalla de la sección 9:
    - selector de plataforma;
    - «Invitaciones abiertas» (solo `es_invitacion`);
    - «Corriendo ahora», que incluye las ofertas `pending` de MeLi (aceptadas, aún sin empezar; P2 #5 del relevo);
    - simulador, con el descuento propio y el cupón de Amazon con su cargo capturado;
    - pie «Leído hace X horas», con un aviso arriba a las 36 h.
- [ ] **El resultado que se ve:** la pantalla con los datos del día.
- [ ] **Unitarias** (dinero):
  - `evaluar(...)`, con un caso por cada regla de `sin_datos` y por cada veredicto. Las reglas de edad usan una fila de 47 h, que vale, y una de 49 h, que no.
  - `prototipo.evaluar` y `app.promos.evaluacion.evaluar` dan el mismo veredicto en cada caso de `tests/fixtures/promociones01_casos.json`. Así el prototipo y el código no pueden divergir.
- [ ] **Local:** `orbit-verify` con `launch`, `doctor` y `drive-promociones`, sobre la siembra.
  - Pasa si se ven las invitaciones sembradas con su veredicto y el simulador recalcula sin guardar nada.
  - Las capturas van en el PR, a 390 px y en escritorio.
  - Cada texto se lee como usuario final, sin jerga.
- [ ] **En vivo:** `despliegue/p5.sh`, solo lectura contra producción. Pasa si:
  - `GET /promociones` responde 200 en las tres plataformas;
  - los conteos por promoción de la página cuadran con `v_promo_vigente`;
  - el tiempo de respuesta queda en 1.5 s o menos.
- [ ] **Rendimiento:** dentro de `p5.sh`, el tiempo de `/promociones` contra `/cortes`, medido en la misma corrida. Falla si pasa de 1.5 s.
- [ ] **Integración:** la revisa Opus como cualquier PR. No espera a David: el plan aprobado es su autorización completa (memoria `plan-es-autorizacion-completa`).

## S5. Sonda de sellado de Mercado Libre (bloque 5)

lane: gate
despliegue: ninguno (script de sonda)

- [ ] **Depende de:** P2 y P5 desplegados.
- [ ] **Archivos:**
  - `docs/evidencia/promociones-01/sonda-meli-escritura.py`
  - `docs/evidencia/promociones-01/sonda-meli-escritura.out.txt`
- [ ] **El cambio:** un script con la ceremonia de `tools/precio_sonda.py`: por defecto es **dry-run**, y solo escribe con `--acepto-mutacion-real --go`.
  1. **Antes de escribir:**
     - Elige la publicación activa con invitación DEAL abierta y menos piezas en 180 días, con cuenta S4, y la nombra.
     - Exige `GET /items/{id}` con `status=active` y `original_price` nulo, y guarda `price` y `original_price`.
     - Exige `GET /seller-promotions/items/{id}` sin ninguna oferta `started` ni `pending`.
     - Prueba con GET las dos rutas. Escribe en `/seller-promotions` si responde; `/marketplace/seller-promotions` solo si la primera no responde.
  2. **POST** de aceptación al precio mínimo (5 %).
  3. **GET** con sondeo acotado (hasta 2 minutos): la oferta pasa a `pending` o `started`.
  4. **DELETE** de salida.
  5. **GET** con sondeo acotado: la oferta vuelve a `candidate`.
  6. **`GET /items/{id}`**: `price` y `original_price` iguales a los del paso 1.
- [ ] **Limpieza ante cualquier fallo:** los pasos 2 a 5 van dentro de `try … finally`.
  - Si se **intentó** el POST y no se confirmó la salida (`candidate` después del DELETE), el `finally` manda el DELETE **siempre**, con 3 reintentos, sin depender de un GET inmediato que todavía podría ver `candidate` por la demora de propagación. Un DELETE sobre algo no aceptado falla sin daño.
  - Después confirma con un sondeo corto de GET (hasta 2 minutos).
  - Si aun así queda una oferta, la salida lo dice en la primera línea con la instrucción para salir desde el panel. La exposición máxima es 1 publicación con 5 % de descuento.
- [ ] **En vivo:** la salida del script es la evidencia (respuestas pasadas por `scrub`). Pasa si el estado final es igual al inicial: precio, `original_price` y ofertas.

## P6. Escritura en Mercado Libre: `promo_accion`, puerta sellada, modos y botones

lane: codigo
despliegue: tools/despliegue/desplegar.sh (con la migración 0110), con el modo `off`

- [ ] **Depende de:** S5 sellada.
- [ ] **Archivos:**
  - `app/meli/promo_write_client.py`, `app/promos/acciones.py`, `app/api_promos_write.py`, `app/main.py` (montar el router)
  - `app/promos/__main__.py`: subcomando `modo`
  - `migrations/0110_promociones01_acciones.sql` y su reversa
  - `verify/Launch.md` y `verify/Doctor.md`: de 104 a 105 tablas
  - `app/config_write.py` (clave `promos_escritura` por plataforma) y `app/etiquetas.py`
  - `app/templates/promociones.html` y `app/static/js/promociones.js`
  - `app/promos/meli.py`: el cierre por observación al ingerir
  - `tests/test_arq_precio_m.py` (candados nuevos de POST y DELETE y de su importador) y `tests/test_architecture.py` (techos)
  - `tests/test_api_promos_write.py`: la misma introspección que `tests/test_api_write.py:320`, porque toda ruta POST de `app/api_promos_write.py` declara `exige_token` antes de la conexión.
  - `.cursor/skills/verify-orbit/helpers/orbit-verify` y `features/promociones.md`
  - `tests/test_promociones01_p6_*.py`, más `docs/evidencia/promociones-01/despliegue/p6.sh` y `p6-encendido.sh`
- [ ] **El cambio:** la sección 8 del diseño para Mercado Libre, con la precisión de los índices que el diseño ya tiene.
  - **Estados de `promo_accion`:** `pendiente → aceptada | rechazada | enviada_sin_acuse → observada_activa | observada_no_activa | terminada_sin_observar | superada`.
  - **Columnas para P7:** la 0110 crea desde el inicio `ventana_inicio timestamptz` y `ventana_fin timestamptz`, con un CHECK de que vengan las dos o ninguna y de que `ventana_fin > ventana_inicio`. P7 no lleva migración.
  - **Clave de oferta de Amazon en `promo_accion`:** las filas del precio rebajado usan una clave constante por SKU, `promo_ref = 'discounted_price'` y `clave_oferta = ''`. Las fechas viven en `ventana_inicio` y `ventana_fin`, y hay una sola ventana a la vez por SKU. Así los índices, `superada` y el cierre cubren el SKU entero aunque cambien las fechas en el mismo día. En `promo_observacion`, `clave_oferta` sigue siendo el inicio de la ventana (diseño 6.1): son observaciones, no acciones.
  - **Índice 1:** `UNIQUE (platform, promo_ref, clave_oferta, externo) WHERE estado = 'pendiente'`. No hay dos llamadas en vuelo sobre la misma oferta.
  - **«Salir» sobre un `aceptar` `pendiente` huérfano** (más de 5 minutos): antes del INSERT del «Salir», `app_admin` cierra la huérfana como `terminada_sin_observar` (el trigger lo permite solo con esa antigüedad). Si el `pendiente` es más joven, la llamada sigue en vuelo y «Salir» responde «esperando confirmación».
  - **Índice 2:** `UNIQUE (…, accion) WHERE estado IN ('pendiente','aceptada','enviada_sin_acuse')`. No hay doble «Aplicar» ni doble «Salir».
  - **«Salir» siempre puede insertarse** sobre un `aceptar` en `aceptada` o `enviada_sin_acuse` (P2 #1 del relevo): un DELETE sobre algo no aceptado falla sin daño y queda `rechazada`.
  - **Acción superada:** al sellar `aceptada` una acción, `app_admin` pasa a `superada` la acción contraria anterior de la misma oferta que siga en `aceptada` o `enviada_sin_acuse` (P2 #2). El trigger permite solo esa transición a ese rol. Eso habilita aceptar → salir → aceptar en el mismo día.
  - **Cierre por observación:**
    - solo se juzga la última acción efectiva de cada oferta, y las anteriores cierran `terminada_sin_observar`;
    - solo con observaciones de una corrida que empezó después del sello, con margen de 2 minutos (espejo de `despues_de`);
    - «no vista» en una corrida que se saltó esa publicación no cierra nada;
    - `pending` de MeLi cuenta como `observada_activa`;
    - compara el precio observado con `precio_pedido`;
    - una huérfana `pendiente` de más de 5 minutos la cierra la lectura.
  - **Tabla de respuestas completa:**

    | Respuesta | Qué pasa |
    |---|---|
    | 2xx | `aceptada` |
    | 400, 404, 409 y otros 4xx | `rechazada` |
    | 401 / 403 | `rechazada`, sin reintento |
    | 429 | Un reintento; si vuelve a dar 429, `rechazada` con motivo |
    | 5xx o timeout | `enviada_sin_acuse`, sin reintento |
    | Cualquier otra | `enviada_sin_acuse` |

  - **Modos:**
    - `python -m app.promos modo --platform meli --modo off|live --actor <nombre>` escribe con `ORBIT_DSN_ADMIN` por `config_write.guarda_config`. Nunca con SQL a mano.
    - «Aplicar» exige `live`. «Salir» funciona en `off` y en `live`.
    - El acuse guardado pasa por `scrub`.
  - **Botones** en «Invitaciones abiertas» y «Corriendo ahora». Para aplicar, el precio se elige dentro del rango de la invitación.
- [ ] **El resultado que se ve:** con el modo `off`, «Aplicar» aparece deshabilitado con su motivo, y «Salir» funciona sobre cualquier promoción activa.
- [ ] **Unitarias** (dinero), por `aplicar_accion(conn, accion_id)` y por el cierre dentro de `ingesta_promos(...)`, con transporte falso armado con los cuerpos de S5:
  - Una fila por cada respuesta de la tabla.
  - Doble clic: el índice lo rechaza.
  - «Salir» inmediato sobre `aceptada` y sobre `enviada_sin_acuse`.
  - «Salir» sobre un `aceptar` `pendiente` de 6 minutos: lo cierra y pasa. Sobre uno de 1 minuto: responde «esperando confirmación».
  - Aceptar → salir → aceptar en el mismo día.
  - Una huérfana `pendiente` la cierra la lectura.
  - Un relámpago que terminó antes de la lectura: `terminada_sin_observar`.
  - En `off`: «Aplicar» se rechaza y «Salir» pasa.
  - Un 5xx no se reintenta.
- [ ] **Local:** `orbit-verify` con `drive-promociones`: en `off`, «Aplicar» deshabilitado y «Salir» habilitado.
- [ ] **En vivo:** `despliegue/p6.sh`, solo lectura contra producción. Pasa si:
  - la migración está aplicada;
  - `promo_accion` está vacía;
  - el modo efectivo es `off`: la clave `promos_escritura.meli` falta o vale `off` (la ausencia cuenta como `off`, por diseño);
  - `GET /promociones` responde 200 y, en las invitaciones abiertas, «Aplicar» aparece deshabilitado con el motivo «modo apagado». «Salir» solo se comprueba si hay filas en «Corriendo ahora»; hoy no hay, y el caso con filas lo cubre `orbit-verify`.
- [ ] **Encendido:** paso propio del coordinador, después de desplegar P6 y de que `p6.sh` pase. `python -m app.promos modo --platform meli --modo live --actor coordinador`, y `despliegue/p6-encendido.sh` comprueba la configuración. Encender solo habilita los botones: cada aceptación o salida real es un clic de David (decisión 2).
- [ ] **Integración:** la revisa Opus. No espera a David.

## S7. Sonda de Amazon: `merge` de precio rebajado (bloque 7)

lane: gate
despliegue: ninguno (script de sonda)

- [ ] **Depende de:** P1 y P2 desplegados.
- [ ] **Archivos:**
  - `docs/evidencia/promociones-01/sonda-amazon-merge.py`
  - `docs/evidencia/promociones-01/sonda-amazon-merge.out.txt`
- [ ] **El cambio:** sobre 1 SKU de Amazon MX de poca venta. Dry-run por defecto; solo escribe con `--acepto-mutacion-real --go`.
  1. **Antes de escribir:**
     - Elige el SKU y lo nombra.
     - Exige un GET de Listings con HTTP 200, `our_price` presente y ningún descuento vigente o futuro.
     - Guarda `productType`, `our_price` y `summaries[0].lastUpdatedDate`.
  2. **`merge`** con una ventana de **mañana a pasado mañana**, que todavía no vende con descuento. Sondeo acotado de GET (hasta 10 minutos) hasta ver la ventana, con el precio de lista igual.
  3. **El `replace` del motor** (`construir_cuerpo_parche`) con `our_price + 0.01`. Sondeo acotado hasta ver en el **mismo** GET el precio nuevo **y** la ventana. Eso demuestra que el `replace` ya se procesó y no la borró. Después, el `replace` de vuelta al precio original, con sondeo hasta verlo.
  4. **`merge`** con `"discounted_price": null`. Sondeo hasta ver que ya no hay descuento y que el precio de lista es el original.

  La aceptación de cada PATCH es `_estado_aceptado` (2xx con `submissionId` y `status=ACCEPTED`).
- [ ] **Limpieza ante cualquier fallo:** los pasos 2 a 4 van dentro de `try … finally`. Ante cualquier error después de intentar el primer `merge`, el `finally`:
  - manda el `merge` con `null` (3 reintentos), siempre que se haya intentado el primer `merge`;
  - manda el `replace` al `our_price` original (3 reintentos), siempre que se haya **intentado** el paso 3, aunque su GET no lo haya visto. Es idempotente;
  - confirma con sondeo de GET que no hay descuento y que `our_price` volvió al valor inicial.

  Si algo queda, la salida lo dice en la primera línea con la instrucción para corregirlo en Seller Central. La ventana es futura, así que nadie compra con descuento mientras tanto.
- [ ] **En vivo:** la salida es la evidencia. Pasa si el estado final es igual al inicial y el paso 3 vio juntos el precio nuevo y la ventana.

## P7. Escritura del precio rebajado de Amazon

lane: codigo
despliegue: tools/despliegue/desplegar.sh, con el modo `off`

- [ ] **Depende de:** S7 sellada y P6 integrado.
- [ ] **Archivos:**
  - `app/promos/amazon_escritura.py`, `app/promos/acciones.py`, `app/api_promos_write.py`
  - `app/spapi/write_client.py` y `tests/test_spapi_write_client.py`: permiso de reversa, ver abajo.
  - `app/templates/promociones.html` y `app/static/js/promociones.js`
  - `tests/test_architecture.py` (`PERMITIDOS_IMPORTAR_SPAPI_WRITE`, con razón)
  - `app/promos/amazon.py`: el cierre por observación
  - `.cursor/skills/verify-orbit/helpers/orbit-verify` y `features/promociones.md`
  - `tests/test_promociones01_p7_*.py`, más `docs/evidencia/promociones-01/despliegue/p7.sh` y `p7-encendido.sh`
- [ ] **El cambio:** el bloque 7 de la sección 8 del diseño.
  - **Escritura:** `merge` con selectores y solo `discounted_price`; «Salir» con `null`. Sin GET vivo, sin candado y sin `GRANT`.
  - **Permiso de reversa en `SpapiWriteClient`:** hoy se niega a construirse fuera de `live` (`app/spapi/write_client.py:111`). Gana una operación de reversa: con `modo_confirmado != "live"` solo acepta un `merge` cuyo único contenido sea `"discounted_price": None`. Cualquier otro cuerpo sigue rechazado. La prueba de superficie pública de `tests/test_spapi_write_client.py` se actualiza con su razón.
  - **Rechazo del clic:** si Listings dice `vigente_o_futuro`, si hay un `aceptar` abierto del mismo SKU o si la lectura tiene más de 36 h.
  - **Botón «Salir»:** avisa que quita también lo puesto en Seller Central.
  - **Formulario:** precio rebajado, inicio y fin, con la misma cuenta del simulador.
  - **`promo_accion`** se reutiliza tal como la creó la 0110, con `ventana_inicio` y `ventana_fin` y la clave constante `promo_ref = 'discounted_price'`, `clave_oferta = ''` (P6).
  - **Modos:** el subcomando `modo` de P6 con `--platform amazon_mx|amazon_us`.
- [ ] **El resultado que se ve:** con el modo `off`, el formulario existe y «Aplicar» está deshabilitado.
- [ ] **Unitarias** (dinero), por `aplicar_accion(...)` con transporte falso armado con los cuerpos de S7:
  - 200 con `ACCEPTED` → `aceptada`.
  - 200 con `INVALID` → `rechazada`.
  - 5xx → `enviada_sin_acuse`.
  - Cada una de las tres causas de rechazo del clic.
  - «Salir» manda `null`.
  - En `off`: «Aplicar» se rechaza y «Salir» pasa por el permiso de reversa. Un `merge` con otro contenido se rechaza en `off`.
  - El cuerpo pasa `_exigir_cuerpo_serializable`.
- [ ] **Local:** `orbit-verify` con `drive-promociones` en Amazon: el formulario con «Aplicar» deshabilitado en `off`.
- [ ] **En vivo:** `despliegue/p7.sh`, solo lectura. Pasa si el modo efectivo es `off` en `amazon_mx` y `amazon_us` (clave ausente o `off`), y `GET /promociones?plataforma=amazon_mx` responde 200 con el formulario y «Aplicar» deshabilitado.
- [ ] **Encendido:** paso propio del coordinador, después de desplegar P7 y de que `p7.sh` pase. El subcomando `modo` con `--modo live` en `amazon_mx` y `amazon_us`, y `despliegue/p7-encendido.sh` comprueba la configuración. Cada precio rebajado real es un clic de David.
- [ ] **Integración:** la revisa Opus. No espera a David.

---

## Auditoría del conjunto y despliegue por olas

- **Auditoría:** antes de cada ola que despliega código, un modelo distinto al implementador audita el diff acumulado contra la base. Sus P0/P1 siguen la política de rondas (3 + 1 relevo; si queda uno abierto, el PR pasa a Draft y se sigue con la tarea independiente siguiente).
- **Olas:**
  1. P1.
  2. P2 y P3.
  3. P4 y P5.
  4. S5 y P6.
  5. S7 y P7.
- **Al desplegar cada ola:** se corren los scripts de comprobación de sus PRs. Si alguno falla, la ola se detiene y se aplica la sección «Marcha atrás».

## Lo que queda sin probar hasta las sondas

- Los cuerpos de aceptación de Mercado Libre por tipo, y cuál de las dos rutas acepta escritura (S5).
- El `merge` de Amazon con ventana futura, y que el `replace` del motor no la borre (S7).
- La base del reembolso de una co-fondeada (diseño, sección 11, punto 3). Se confirma con el primer pedido co-fondeado real. Hasta entonces, el evaluador usa el supuesto conservador y la pantalla lo dice.
- Los porcentajes de una co-fondeada en la lectura por promoción: hoy no hay ninguna.

## Revisión

Autor del plan: Claude Opus 5.5. Revisor: Gemini 4 Neon XHigh, adversarial y de solo lectura.

- **Ronda 1: CAMBIOS REQUERIDOS, con 10 P1 y 5 P2.** Cada uno se verificó contra el código y se incorporó en esta versión:
  1. Índices de `promo_accion` contra los P2 #1 y #2 del relevo → estado `superada`; «Salir» siempre insertable.
  2. «Salir» en `off` contra la guarda de `SpapiWriteClient` → permiso de reversa en P7.
  3. Conteo de tablas de `verify/` → P3 (104) y P6 (105).
  4. `parse_float` en `_ingesta.py` y suites con lista de migraciones → P1.
  5. Candados y llamadores de `precio_vivo`, `precio_mercado_base.py`, cubo de Listings y suites de precios → P2.
  6. CSV no versionados, candado AST de `estimacion_reader.py`, navegación, CSP y `orbit-verify` → P5.
  7. Encendido sin CLI, router sin montar, candado de `exige_token`, `pending` de MeLi y `orbit-verify` mezclado con producción → P5, P6 y P7.
  8. Sondas sin limpieza ante fallos ni ceremonia, y paso 3 de S7 sin discriminar → S5 y S7.
  9. Líneas base de rendimiento mezcladas, cron de P4 incompleto y esperas por horario → P1, P2 y P4.
  10. Marcha atrás contra `rollback.sh` → sección «Marcha atrás».
- **P2 incorporados:**
  - el candado de moneda por plataforma (Reglas);
  - `app\.promos` en la guarda de procesos de `comun.sh` (P3);
  - los candados nuevos de POST y DELETE (P6);
  - el margen de reloj del cierre (P6).
- **P2 no incorporado:** el quinto, que señalaba como errata el nombre del autor. El nombre es correcto.
- **Ronda 2: CAMBIOS REQUERIDOS, con 6 P1 nuevos.** Las correcciones 2, 3, 4, 6 y 10 de la ronda 1 quedaron resueltas. Los 6 se verificaron y se incorporaron:
  1. Una reversa con promoción activa: confirma el cambio original por precio de lista y no escribe → P2.
  2. `tests/test_precio_sonda.py` y las imitaciones de `precio_vivo` → P2.
  3. Predicados de `p1.sh` y `p3.sh` (llamadas reales de 76 a 101; sin correr scripts que sobrescriben salidas versionadas) → P1 y P3.
  4. Modo `off` efectivo con la clave ausente, y «Salir» sin filas activas → P6 y P7.
  5. Ventanas en la 0110 y clave constante del precio rebajado de Amazon en `promo_accion` → P6 y P7.
  6. El `finally` de las sondas manda la limpieza siempre que se intentó escribir → S5 y S7.
- **Ronda 3: APROBADO, sin P0/P1.** Neon verificó las 6 correcciones de la ronda 2 contra el código, y también los techos (`wc -l`), los candados (`test_arq_precio_m.py`, `test_schema_docs.py`, `test_ingesta_cron.py`, `test_ui_navegacion.py`), la guarda de `comun.sh` y las 9 filas de la matriz de fallos del diseño.
