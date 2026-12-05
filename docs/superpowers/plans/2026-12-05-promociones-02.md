# Plan de implementación: PROMOCIONES 02 (pendientes de PROMOCIONES 01)

- **Pedido de David (2026-12-05):** convertir en el siguiente encargo las mejoras que dejaron las auditorías de PROMOCIONES 01.
- **Veredicto del plan:** Gemini 4 Neon XHigh en 3 rondas y relevo de Claude Fable: **APROBADO, sin P0/P1** (sección «Revisión»).
- **Diseño que manda:** [docs/superpowers/specs/2026-12-04-promociones-01-design.md](../specs/2026-12-04-promociones-01-design.md) (v7). Este plan no lo rehace: corrige lo que el uso real y las auditorías mostraron. Si un punto choca con el diseño, este plan lo dice y corrige el diseño en el mismo PR.
- **Fuentes de los pendientes:** los informes de auditoría de Opus de las olas 2 a 5 (copiados en `docs/evidencia/promociones-02/auditorias-promociones-01/`) y las notas de cierre del coordinador.
- **Base verificada (2026-12-05):** `origin/master` `6be88676`; producción en `f705e0cd` (solo cambia un documento de evidencia).
  - Última migración: `0110_promociones01_acciones.sql`. Este plan usa solo la 0111.
  - `app/etiquetas.py` está en su techo (1180/1180): este plan no le agrega etiquetas.
  - `app/promos/acciones.py` tiene **899 líneas** (`MAX_LINEAS_MODULO = 900`): antes de sumarle nada se parte (PR A, paso 0).
  - Estado en producción: `promos_escritura = {meli: live, amazon_mx: live, amazon_us: live}`, `precio_modo_global = shadow`, `promo_accion` con 0 filas.

## Qué cambia

Los botones de promociones ya escriben en Mercado Libre y Amazon. Este encargo los vuelve más seguros ante un error de dedo y ante fallos de red, hace que el motor de precios vea una promoción de Mercado Libre que esté corriendo, y cierra los detalles chicos de las auditorías. Además, intenta medir cuánto devuelve Mercado Libre en una promoción compartida, para dejar de suponerlo.

## Decisiones por defecto (David puede cambiarlas sin rehacer el plan)

1. **Tope de descuento: 30 %** sobre el precio de referencia, igual en las tres plataformas. Vive en una sola constante, `TOPE_DESCUENTO`, en `app/promos/modelo.py`, y la pantalla lo muestra.
2. **Precio de referencia del tope:**
   - Amazon: el `our_price` de la última lectura de Listings (la misma que ya exige `valida_clic_aceptar`, tope 36 h).
   - Mercado Libre: la última fila de `meli_publicacion_observation` de 36 h o menos. Con `precio_original_estado = 'con_original'` se usa `precio_original`; con `'ninguno'` (o `NULL`, filas anteriores a la 0108) se usa `precio`; con `'ilegible'` no hay referencia, porque `precio` ya puede ser un precio rebajado y aplicar el tope sobre él daría un descuento en cascada.
   - Sin referencia legible no se aplica (falla en cerrado, 422).
   - La pantalla toma la referencia de la misma función que el servidor (`precio_de_referencia`, en su versión por lote), no de `estimacion_escenario` ni de `promo_observacion`. Así lo que se ve y lo que se valida es el mismo número.
3. **Mercado Libre: «Aplicar» y «Salir» solo para DEAL**, el único tipo sellado por S5. Los demás tipos dicen «este tipo de promoción todavía no se puede aplicar desde Orbit; hazlo desde el panel de Mercado Libre» y el servidor los rechaza. Se abren después, uno por uno, con su propia sonda.
4. Sin avisos de Telegram (decisión 3 de PROMOCIONES 01).

## Destino de cada pendiente

Cada nota tiene destino. «No aplica» lleva su razón.

| Origen | Nota | Destino |
|---|---|---|
| Ola 5 #1 | «Aplicar» de Amazon sin tope de precio | **PR A** (A1) |
| Cierre #1 | Tope en el formulario de Amazon | **PR A** (A1, también MeLi) |
| Ola 4 #5 | Cuerpo de DEAL para todos los tipos de MeLi | **PR A** (A2) |
| Ola 4 #4 | Precio de MeLi con más de 2 decimales deja una huérfana | **PR A** (A3) |
| Ola 4 #1 | Una `pendiente` huérfana de «Salir» bloquea hasta la lectura diaria | **PR A** (A4) |
| Ola 5 #7 | «Salir» `enviada_sin_acuse` bloquea otro «Salir» hasta la lectura diaria | **PR A** (A4) |
| Ola 5 #6 | Error fuera de la tabla deja la fila `pendiente` | **PR A** (A4: la cierra el siguiente clic tras 5 min) |
| Ola 4 #3 | `CheckViolation` en el límite de 5 min → HTTP 500 | **PR A** (A5) |
| Ola 4 #2 | `_sella` no revisa `rowcount` | **PR A** (A6) |
| Ola 4 #7 | `actor` no se guarda | **PR A** (A7, migración 0111) |
| Ola 5 #2 | «Salir» de Amazon solo desde el desplegable del simulador | **PR A** (A8) |
| Ola 4 #8 | Candado AST de POST/DELETE solo en `app/meli/` | No aplica: defensa hipotética. El candado de importador ya protege la puerta de escritura (lo dice la propia auditoría), y extender el AST a todo `app/` exige excluir los decoradores de los routers y conocer los métodos indirectos (`_mutate`, `_request`) de Ads: mucho mecanismo para un riesgo que hoy no existe. |
| Ola 4 #6 | Matriz dice `enviada_sin_acuse` sin cuerpo; el código sigue lo sellado | **PR A** (corrige el texto del diseño) |
| Ola 4 #10 | Prueba de la reversa no evalúa la sonda | **PR A** (A7, la prueba de la 0111 sí la evalúa; se corrige también la de la 0110) |
| Cierre #2 | `GET /items` no muestra `original_price` durante un DEAL | **PR B** (B1, B2) |
| Ola 2 #8 | En MeLi una promoción programada no cuenta como `en_promocion` | **PR B** (B1, B2) |
| Ola 2 #6 | Cierre de MeLi con `precio_original_estado = ilegible` compara contra la venta | **PR B** (B3) |
| Ola 3 #5 | Simulador acepta un producto de otra plataforma | **PR C** |
| Ola 3 #7 | Simulador cortado en 200 productos | **PR C** (aviso «mostrando 200 de N»; «Salir» ya no depende de él tras A8) |
| Ola 3 #6 | Montos sin `$` en el simulador | **PR C** |
| Ola 3 #3 | Corrida de Amazon abierta sin sellar si faltan credenciales | **PR C** (también el mismo patrón en `meli.py`) |
| Ola 3 #4 | `_monto_moneda` descarta la moneda | **PR C** |
| Ola 2 #1 | `ON CONFLICT DO NOTHING` no cuenta duplicados | **PR C** (solo el conteo; el colapso de dos `PRICE_DISCOUNT` sin `ref_id` en un item queda como nota: exige dos descuentos propios a la vez y cambiar `clave_oferta` rompería la fusión de DEAL entre lecturas) |
| Ola 2 #2 | `get_lista` lee un `ultimo_estado` viejo | **PR C** |
| Ola 2 #10 | `test_put_solo_en_write_client` falla en `master` | Ya resuelto en la Ola 4: la prueba compara contra `ads/write.py` y `meli/write_client.py` (`tests/test_arq_precio_m.py:64-68`). |
| Ola 2 #9 | Texto del diseño 6.4 («3 estados») | **PR C** (corrige el texto) |
| Cierre #3 | Base real del reembolso de una co-fondeada | **S8**. Si la sonda sella el contrato, PR D va con su propia adenda de plan revisada antes de programar. |
| Ola 2 #7 | Amazon: sin ingesta de Listings del día, `en_promocion = False` | No aplica: `estado_vivo` relee Listings antes de escribir y salta. Cambiar el criterio de decisión del motor pide su propio diseño (afecta la compuerta de movimiento masivo). |
| Ola 5 #4 | La reversa no ata `marketplace_id`/`currency`/`audience` a la plataforma | No aplica: defensa hipotética; el cuerpo siempre lo arma `construir_cuerpo_merge` y quitar es la dirección segura. |
| Ola 5 #5 | Cierre compara `start_at` exacto | No aplica: solo cambia la etiqueta (`observada_no_activa`), sin dinero, y un nuevo «Aplicar» lo frena `vigente_o_futuro`. |
| Ola 4 #9 | Acción efectiva sin fecha de cierre si la oferta desaparece | No aplica: se corrige sola cuando la oferta reaparece; no bloquea clics (A4 cubre el bloqueo). |
| Ola 5 #3, Ola 2 #3/#4/#5, Ola 3 #2, Cierre (umbral de `p2.sh`) | Scripts de comprobación de olas ya cerradas | No aplica: esos scripts no se vuelven a correr. Los scripts nuevos de este plan llevan el margen absoluto desde el inicio. |
| Ola 3 #1 | `limit=100` y `updateDateAfter` de `app/promos/amazon.py` sin contrastar | Ya resuelto: el despliegue de la Ola 3 los usó en vivo con HTTP 200 (`docs/evidencia/promociones-01/despliegue/ola3-p4-p5.md:274-284`). |

## PRs en orden de aterrizaje

| PR | Qué | Depende de | Ola | Toca la interacción |
|---|---|---|---|---|
| **A** | Clic seguro: tope, solo DEAL, centavos, huérfanas y reintento de «Salir», `actor` (0111), «Salir» de Amazon en «Corriendo ahora», «Salir» de MeLi justo después de «Aplicar» | — | 1 | Sí |
| **B** | El motor ve las promociones de Mercado Libre | — | 1 | No |
| **C** | Detalles de lectura, simulador e ingesta | A integrado (comparten `lectura.py` y la plantilla) | 2 | Sí (textos del simulador) |
| **S8** | Sonda de solo lectura: descuentos en pedidos de Mercado Libre | — | 2 | No |
| **D** | Lectura diaria del reembolso real: **fuera de este plan**. Si S8 sella el contrato, entra con su propia adenda (matriz completa, esquema de la 0112 y fórmula de `evaluacion.py`) revisada antes de programar | S8 sellada y adenda aprobada | — | — |

A y B son independientes y salen de `master`. Una ola se despliega completa y pasa sus comprobaciones antes de integrar la siguiente.

## Reglas de AGENTS.md que este plan fija por escrito

- **Regla 1 (un dueño):** el tope vive en `app/promos/modelo.py` (puro) y lo llaman los dos caminos de «Aplicar». El precio de referencia lo lee una sola función nueva en `app/promos/` (no en la API ni en la plantilla).
- **Regla 4:** el tope compara `Decimal` con `Decimal` de la misma moneda. Si la moneda de la referencia no es la de la plataforma, se rechaza.
- **Regla 7:** la 0111 lleva su reversa, y la reversa se prueba antes de encender nada. Los botones siguen en `live` durante el despliegue: la columna nueva es opcional y el código anterior no la lee.
- **Regla 8:** antes de fijar la forma de `/orders/{id}/discounts`, S8 la lee en real.
- **Regla 9:** cada arreglo de A, B y C trae una prueba que falla en `master` y pasa con el cambio; la salida antes/después va pegada en el PR.
- **Pruebas solo donde cuesta caro:** una prueba por comportamiento que mueve dinero o bloquea un clic. Los textos y el símbolo `$` se comprueban con `orbit-verify`, no con pruebas unitarias.

## Comandos de comprobación (los mismos en todos los PRs)

- Pruebas: `uv run --frozen python -m pytest -q` en Linux/WSL. Los fallos previos se anotan comparando contra `master` en el mismo entorno.
- Estilo: `ruff check app tests tools` limpio. Grafo: `graphify update .`.
- Lecturas de producción: `ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X'`.
- Despliegue: `tools/despliegue/desplegar.sh` y `tools/despliegue/checklist.sh`; la 0111 con el procedimiento de `docs/DEPLOY.md`.
- Scripts de comprobación en `docs/evidencia/promociones-02/despliegue/<pr>.sh`: solo lectura, sin POST a la API, sin escribir archivos versionados, portables a GNU y BSD (sin `head -n -1`).

## Marcha atrás

- **PR A antes de la primera fila con `actor`:** se comprueba `SELECT count(*) FROM promo_accion WHERE actor IS NOT NULL` = 0 y se corre `rollback.sh` (código + reversa de la 0111).
- **Después:** `git revert` del PR y `desplegar.sh`; la 0111 se queda (columna opcional, el código anterior no la lee).
- **PR B y C:** `git revert` y `desplegar.sh`.

---

## PR A. Clic seguro

### Paso 0: partir `acciones.py` (restar antes de sumar)

- Mover a `app/promos/acciones_amazon.py`: `crea_aceptar_amazon`, `crea_salir_amazon`, `_veredicto_amazon`, `cerrar_acciones_amazon_por_observacion` y sus SQL (`_SQL_INSERTA_AMAZON`, `_SQL_EFECTIVAS_AMAZON`, `_SQL_OBSERVACIONES_AMAZON`, `_SQL_LECTURA_DEL_SKU`).
- Los llamadores (`app/api_promos_write.py`, `app/promos/amazon.py`, pruebas) importan del módulo nuevo. Sin reexportar desde `acciones.py`.
- Este paso va en su propio commit, sin cambio de comportamiento: la batería completa pasa igual antes y después.

### A1. Tope de descuento

- `modelo.py`: `TOPE_DESCUENTO = Decimal("0.30")` y una función pura:
  `valida_tope(precio: Decimal, referencia: Decimal, moneda_precio, moneda_ref) -> None`.
  - Rechaza si las monedas difieren, si `precio >= referencia` («ese precio no es un descuento») o si `precio < referencia * (1 - TOPE_DESCUENTO)` («descuento mayor al 30 %; si lo quieres, hazlo desde el panel»).
- `app/promos/referencia.py` (nuevo, solo lectura): `precio_de_referencia(conn, plataforma, externo, ahora) -> (Decimal, moneda)` con las reglas de la decisión 2. Levanta `SinReferencia` si no hay fila de 36 h o menos, o si el precio no es legible.
- `crea_aceptar` (MeLi) y `crea_aceptar_amazon` llaman a las dos **antes** del INSERT, después de validar el modo. Las excepciones salen como `PrecioFueraDeRango` → HTTP 422 con el texto en español. `crea_aceptar` gana el parámetro `ahora: dt.datetime | None = None` (lo necesitan el tope de 36 h y las huérfanas de A4), igual que los otros tres `crea_*`.
- `lectura.py` arma la referencia de cada formulario de «Aplicar» con `precios_de_referencia(conn, plataforma, claves, ahora)` (la versión por lote, mismo SQL y mismas reglas). En Amazon la clave es el `seller_sku` (`p["sku"]`), no el ASIN de `p["externo"]`; en MeLi, el `item_id`. El valor va en un campo propio, `precio_referencia`, sin tocar el `precio_lista` del simulador.
- Pantalla: cada formulario de «Aplicar» muestra, mientras se escribe el precio, «X % de descuento sobre $referencia» y el tope. El botón queda deshabilitado en el navegador fuera del tope, pero quien manda es el servidor. Sin referencia, el formulario dice «sin precio de referencia reciente: no se puede aplicar desde aquí» y el botón queda deshabilitado (hoy hay 8 SKU de Amazon MX sin `our_price`).

### A2. Mercado Libre: solo DEAL

- **Una sola fuente:** en el registro `TIPOS` de `modelo.py`, `se_puede_aplicar` queda en `True` solo para `DEAL` de MeLi (`False` para `LIGHTNING`, `PRICE_DISCOUNT`, `SMART` y `PRICE_MATCHING`; un tipo no registrado ya cae en `TIPO_DESCONOCIDO` con `False`). No hay una segunda constante: todos leen `tipo.se_puede_aplicar`. `lectura.py` agrega `se_puede_aplicar` a cada fila de `invitaciones` y de `corriendo`, y la plantilla decide los botones con ese campo.
- **El tipo siempre sale de la observación:** `crea_salir` deja de confiar en el `tipo` del cuerpo HTTP. Se borra `tipo` de `CuerpoSalir` **y de `CuerpoAplicar`** (donde hoy es obligatorio pero `aplicar_promocion` ya no lo usa), del parámetro de `crea_salir` y del cuerpo que arma `enviaAccion` en `promociones.js`, que es uno solo para «Aplicar» y «Salir». Si se borrara solo de «Salir», el JS dejaría de mandarlo y cada «Aplicar» respondería 422. `tests/test_api_promos_write.py` comprueba que `POST /api/promos/meli/aplicar` y `.../salir` aceptan el cuerpo sin `tipo`, el mismo que manda `promociones.js`. `crea_salir` resuelve siempre el tipo real con `_tipo_de_la_oferta`. Un `tipo` que llegue en el cuerpo se ignora (Pydantic ignora campos extra), así que no puede cambiar lo que se manda.
- **Tres candados, de afuera hacia adentro:** `crea_aceptar` y `crea_salir` rechazan con `AccionNoPermitida` un tipo que no se puede aplicar («este tipo de promoción todavía no se puede aplicar desde Orbit; hazlo desde el panel de Mercado Libre»); `aplicar_accion` lo vuelve a comprobar antes de llamar a la puerta, y `MeliPromoWriteClient.aceptar` y `.salir` lo rechazan antes de tocar la red.
- La plantilla no pinta los botones para esos tipos y muestra ese texto.

### A3. Centavos de Mercado Libre antes del INSERT

- `crea_aceptar` exige `precio == precio.quantize(Decimal("0.01"))` antes del INSERT, con el mismo mensaje que `_texto_precio`.

### A4. Huérfanas y reintento de «Salir»

- Una función común `_prepara_oferta(conn, plataforma, promo_ref, clave_oferta, externo, accion, momento)` corre dentro de la transacción del INSERT, en los cuatro `crea_*`. Es la única dueña de las `pendiente` de la oferta:
  1. Busca **cualquier** `pendiente` de la oferta (no solo de `aceptar`). Si tiene menos de 5 min → `EsperandoConfirmacion` (409). Si tiene 5 min o más → la cierra `terminada_sin_observar` (transición ya permitida a `app_admin`).
  2. Solo para `salir`: si la última `salir` de la oferta está `enviada_sin_acuse`, la marca `superada` con un UPDATE filtrado por `AND accion = 'salir' AND estado = 'enviada_sin_acuse'` (sin tocar `sellada_en`), igual que `_SQL_SUPERA_CONTRARIA`, (transición `enviada_sin_acuse → superada` ya permitida a `app_admin` en la 0110) y deja insertar el nuevo `salir`. «Salir» es idempotente en las dos plataformas (DELETE de MeLi y `merge` con `null` de Amazon), así que reintentar no tiene costo.
  3. Para `aceptar` no hay reintento automático: un `aceptar` `enviada_sin_acuse` sigue bloqueando otro «Aplicar» hasta la lectura. Una `pendiente` huérfana de `aceptar`, en cambio, sí deja otro «Aplicar» tras 5 min: hace falta que el proceso muera entre el HTTP y el sello, y aun así el segundo pedido no apila descuentos (Mercado Libre lo rechaza o cambia el precio; el `merge` de Amazon reemplaza la ventana). La razón queda escrita en la sección 8 del diseño.
- `_SQL_CIERRA_HUERFANA` suma `AND estado = 'pendiente'`. Si `_sella` cerró la fila entre el SELECT y el UPDATE, el UPDATE no toca nada y el trigger no salta.
- **Orden en `crea_aceptar_amazon`:** primero las lecturas que no dependen de acciones (`SkuDesconocido`, `ListingsVigente`, `ListingsViejo` y el tope de A1); después, dentro de `tx_durable`, `_prepara_oferta`; y solo después la comprobación de un `aceptar` efectivo. `_SQL_ACEPTAR_ABIERTO` deja de mirar `pendiente` (de eso se encargan `_prepara_oferta` y el índice 1) y mira solo `aceptada` y `enviada_sin_acuse`.
- **Al pasar de `live` a `off`:** «Salir» sigue funcionando igual, con el cierre de huérfanas y el reintento tras `enviada_sin_acuse`. «Aplicar» queda cerrado por el modo.
- El diseño, sección 8, se corrige con estas dos reglas.

### A5. `CheckViolation` en el límite de 5 min

- `psycopg.errors.CheckViolation` se captura **solo** alrededor del UPDATE de `_SQL_CIERRA_HUERFANA` dentro de `_prepara_oferta`, y se traduce a `EsperandoConfirmacion` (409, «espera unos segundos y vuelve a intentar»). Nunca alrededor del INSERT: un CHECK del INSERT (precio, moneda, ventana, `actor`) es un error real y no se disfraza de espera.

### A6. `_sella` revisa `rowcount`

- `_SQL_SELLO` ya filtra `estado = 'pendiente'`. Si `rowcount == 0`, la fila se cerró como huérfana mientras el HTTP volvía: se registra un aviso en el log con `accion_id` y el acuse saneado, y **no** se corre `_SQL_SUPERA_CONTRARIA`. `_sella` devuelve `bool`. Si es `False`, `aplicar_accion` responde `estado = "terminada_sin_observar"` y en `motivo` el texto «la acción se envió pero ya se había dado por perdida; la siguiente lectura confirma el estado», y `promociones.js` muestra ese `motivo` cuando llega en un 200, en sus dos manejadores (`enviaAccion` y `enviaAmazon`).

### A7. `actor` en `promo_accion` (migración 0111)

- `0111_promociones02_actor.sql`: `ALTER TABLE promo_accion ADD COLUMN actor text`, con `CHECK (actor IS NULL OR btrim(actor) <> '')`. Las filas anteriores quedan `NULL`.
- El trigger de inmutabilidad suma `actor` a la fila que no se puede cambiar (se reemplaza la función con `CREATE OR REPLACE`, copiando la de la 0110 y agregando la columna en los dos `ROW(...)`).
- `0111_reversa_promociones02_actor.sql`: se niega si hay alguna fila con `actor` no nulo; si no, restaura la función de la 0110 y borra la columna. Su sonda (`actor` existe) vuelve a `f`.
- La API pasa `actor` a los cuatro `crea_*`. Cada uno lo normaliza con `actor.strip()` y rechaza una cadena vacía con 422 antes de tocar la base, igual que `cambia_modo_promos`. Así `"   "` nunca llega al CHECK.
- La sonda de la 0111 comprueba la columna, el CHECK y que la función del trigger incluya `actor` en la fila inmutable.
- Prueba de la reversa: aplica 0111, corre la reversa y **evalúa la sonda** después (`f`). Se corrige igual la prueba de la reversa de la 0110 (Ola 4 #10).

### A8. «Salir» de Amazon en «Corriendo ahora»

- `lectura.py` agrega `fuente` a cada elemento de `corriendo`.
- La plantilla pinta «Salir» en Amazon **solo** en las filas con `fuente == "amazon_listings"` (el precio rebajado, `PRICE_DISCOUNT`), con el SKU de la fila y el aviso de Seller Central. Manda a `.../precio-rebajado/salir`. Funciona en `off` y en `live`, como hoy.
- La frase «Salir… es la reversa que siempre está disponible» de MeLi se ajusta: vale para DEAL; los demás tipos se salen desde el panel.
- La ficha `.cursor/skills/verify-orbit/features/promociones.md` se actualiza en PR A y PR C con los selectores y flujos nuevos.
- Las filas de `amazon_promociones` (`COUPON`, `PERCENTAGE_OFF`) no tienen botón: dicen «Cancélala desde Seller Central». Amazon no tiene API para cancelar cupones ni ofertas, y un «Salir» ahí borraría otra cosa.
- El formulario `#promos-amazon-form` («Escribir en Amazon») conserva su «Salir».

### A9. «Salir» de Mercado Libre justo después de «Aplicar»

- Hoy «Corriendo ahora» sale de la última lectura, así que una oferta recién aceptada sigue como invitación (solo con «Aplicar») hasta las 12:58 UTC del día siguiente, y un error se tendría que deshacer desde el panel.
- `lectura.py` cruza cada invitación con `promo_accion`: si la oferta tiene un `aceptar` en `aceptada` o `enviada_sin_acuse` sin un `salir` posterior efectivo, la fila muestra «Aplicada, esperando confirmación» y el botón «Salir» (DEAL), en lugar de «Aplicar». Prueba entrando por `carga_promociones` y `orbit-verify`.

### Matriz de fallos (PR A)

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacío o incompleto | Pieza vecina caída | Cambio de modo, reinicio a la mitad | Prueba |
|---|---|---|---|---|---|---|---|
| Lectura del precio de referencia (base) | Por producto y clic: el tope es de ese precio | No hay red | No aplica | Sin fila de 36 h, precio nulo o `ilegible` → `SinReferencia` → 422, sin INSERT | Ingesta caída → la fila envejece: en MeLi 422 (`SinReferencia`); en Amazon 409 (`ListingsViejo`, que corre antes del tope) | No guarda estado; con `off`, «Aplicar» ya está cerrado antes | `test_tope_*` (en el límite, por encima, por debajo, moneda distinta, sin referencia, `ilegible`), entrando por `crea_aceptar` y `crea_aceptar_amazon` |
| Tipo de la oferta de MeLi (base) | Por oferta: el cuerpo sellado es por tipo | No hay red | No aplica | Sin observación → `OfertaDesconocida` 404; tipo que no se puede aplicar → `AccionNoPermitida` 409 (códigos actuales de `_ERRORES_ACCION`) | — | Igual en `off` y `live` | `test_salir_no_deal_rechazado` y `test_aceptar_no_deal_rechazado`, entrando por `crea_aceptar` y `crea_salir`; `test_salir_tipo_del_cuerpo_no_manda`, entrando por `POST /api/promos/meli/salir` con `tipo="DEAL"` sobre una `LIGHTNING` → 409; `test_puerta_meli_rechaza_no_deal` entrando por `MeliPromoWriteClient.aceptar` y `.salir` con un transporte que falla si se llama |
| INSERT de la acción (base) | Por oferta | No aplica | No aplica | `actor` vacío → 422 antes del INSERT | Base caída → 500 sin red tocada | Proceso muere tras el COMMIT → `pendiente`; el siguiente clic tras 5 min la cierra (A4). `live → off`: «Salir» sigue igual | `test_huerfana_salir_se_cierra_en_el_clic` (`crea_salir`, `crea_salir_amazon`), `test_huerfana_aceptar_amazon_se_cierra` (`crea_aceptar_amazon` con una `pendiente` de más de 5 min), `test_salir_reintenta_tras_sin_acuse` (`crea_salir`, `crea_salir_amazon`), `test_aceptar_sin_acuse_sigue_bloqueando` (`crea_aceptar`, `crea_aceptar_amazon`), `test_limite_5_min_da_409` (`crea_salir`), `test_check_del_insert_no_es_409` (`crea_aceptar_amazon`), `test_salir_en_off_tras_sin_acuse` (`crea_salir_amazon`) |
| HTTP a MeLi o Amazon | Por acción | Igual que hoy: `enviada_sin_acuse`; «Salir» se puede reintentar (A4). Si el primer «Salir» sí llegó y solo se perdió la respuesta, el reintento puede volver 4xx: la pantalla dice «puede que ya hayas salido; la lectura siguiente lo confirma» cuando el rechazado es un reintento de «Salir» | Igual que hoy: `rechazada`, sin reintento | Igual que hoy | — | Fila cerrada como huérfana durante el HTTP → A6 | `test_sello_sobre_huerfana_no_supera`, entrando por `aplicar_accion` |
| Invitación de MeLi con un `aceptar` reciente (A9) | Por oferta | No hay red | No aplica | Sin acción → igual que hoy | — | Igual en `off` y `live` | `test_invitacion_aceptada_muestra_salir`, entrando por `carga_promociones` |
| Pantalla «Corriendo ahora» de Amazon | Por fila: solo el precio rebajado se puede quitar por API | No hay red | No aplica | Sin filas → sin botones | — | Igual en `off` y `live` | `orbit-verify` (`drive-promociones`) con una fila `amazon_listings` (con «Salir») y una `amazon_promociones` (sin botón), entrando por `GET /promociones?plataforma=amazon_mx` |
| 0111 en despliegue | Una vez | — | — | — | — | Despliegue a medias → `rollback.sh` con la reversa (sin filas con `actor`) | `test_0111_reversa_vuelve_la_sonda_a_f` |

### Comprobación en vivo: `despliegue/a.sh` (solo lectura)

Pasa si:
- la 0111 está aplicada (`actor` existe, booleano `t`) y `promo_accion` no cambió de conteo por el despliegue;
- dentro del contenedor, `python -c` con `valida_tope` rechaza un precio igual a la referencia y uno 31 % abajo, y acepta uno 10 % abajo (función pura, sin base ni red);
- `precio_de_referencia` devuelve una referencia para 1 SKU de Amazon MX y 1 publicación de MeLi activos (lectura con `orbit_read`);
- `GET /promociones?plataforma=meli` responde 200: al menos un DEAL con referencia muestra «Aplicar» con el texto del tope (si ese día no hay ninguno, lo cubre `orbit-verify`), y una invitación `LIGHTNING` (hoy hay unas 30 tras la fusión de las dos lecturas) muestra «hazlo desde el panel» y no tiene botones. Si ese día no hay ninguna, el caso lo cubre `orbit-verify`;
- `GET /promociones?plataforma=amazon_mx` responde 200 con el texto del tope. Si «Corriendo ahora» tiene filas `amazon_listings` (`PRICE_DISCOUNT`), cada una trae «Salir» hacia `.../precio-rebajado/salir`; las de `amazon_promociones` (`COUPON`, `PERCENTAGE_OFF`) dicen «Cancélala desde Seller Central» y no tienen botón. Si no hay filas (hoy), los dos casos los cubre `orbit-verify`.

---

## PR B. El motor ve las promociones de Mercado Libre

**Por qué:** en S5, con el DEAL `started`, `GET /items/MLM1890586139` devolvió `price=1189` y `original_price=None` (`docs/evidencia/promociones-01/sonda-meli-escritura.out.txt`). `estado_vivo` y `insumos` de MeLi solo miran `original_price`, así que hoy el motor **no** ve un DEAL corriendo. No hace daño porque el motor está en `shadow`; antes de encenderlo en MeLi tiene que verlo (C2 del diseño).

### B1. `estado_vivo` de MeLi

- Además de `GET /items/{id}`, lee `get_lista("/seller-promotions/items/{id}", {"app_version": "v2"})` (ruta ya permitida por la regex de `get_lista` y por `tests/test_arq_precio_m.py`).
- Cada oferta se traduce con `estado_desde_meli` (vocabulario cerrado). `en_promocion = True` si `original_price` está presente (como hoy), si alguna oferta queda `activa` o `pendiente`, **o** si alguna trae un `status` nulo o desconocido (falla en cerrado). Contar `pendiente` cierra la asimetría con Amazon (Ola 2 #8): una promoción programada también frena la escritura.
- **404** en `/seller-promotions/items/{id}` (publicación no elegible para promociones, diseño 6.4) = sin ofertas: no es error. Se lee con `ultimo_estado` del cliente.
- **400** queda como `PrecioVivoAusente` (en cerrado), aunque la ingesta lo trata como «no elegible». En la corrida real no hubo ni un 400 ni un 404. Antes de encender el motor en Mercado Libre se decide el 400 con evidencia; mientras, con el motor en `shadow`, no tiene efecto.
- Cualquier otro fallo de esa lectura (429/5xx agotados, 401/403, 400, respuesta que no es lista) → `PrecioVivoAusente`, igual que un fallo de `GET /items` hoy. Consecuencias, iguales a las de hoy y escritas aquí para que no sorprendan: en `aplicar` el cambio queda `error` y cuenta para el cortacircuito y `freno_por_error`; en `cerrar_huerfanas` la huérfana se sella `huerfana_sin_patch`; en `revertir_lote` (manual, nunca de corrida) la reversa queda `saltado("sin_precio_vivo")` y se reintenta a mano.
- Si `GET /items` ya trajo `original_price`, no se llama a `get_lista`: ya es promoción, y un fallo aislado de esa lectura no convierte un `saltado("en_promocion")` en error.
- `estado_vivo` exige solo `self._lector` (no `_escritor` ni `_fees`), para que una vitrina de solo lectura pueda llamarlo (`test_vitrina_sin_clientes_solo_lee` sigue en verde).

### B2. `insumos` de MeLi

- Además de `precio_original_estado`, marca `en_promocion` si la última corrida `ok` de `promos_meli` **del día** tiene en `promo_observacion` una oferta del item en `activa` o `pendiente` que no haya terminado. La consulta exacta:
  - corrida: `source = 'promos_meli' AND ok AND (finished_at AT TIME ZONE 'UTC')::date = hoy AND finished_at <= ahora`, la de mayor `id`;
  - ofertas: agrupadas por oferta dentro de esa corrida, espejo de `fusionar()`, porque cada oferta de MeLi tiene dos filas (`por_promocion` con `fin` y `por_publicacion` siempre con `fin = NULL`):
    `WHERE ingest_run_id = %s AND platform = 'meli' AND externo = ANY(%s) GROUP BY promo_ref, clave_oferta, externo HAVING bool_or(estado IN ('activa', 'pendiente')) AND (max(fin) IS NULL OR max(fin) >= %s)`,
    con el `ahora` de la corrida del motor (nunca `now()`). El `fin` de `por_promocion` gana al `NULL` de su hermana, y una oferta que solo vio `por_publicacion` (sin `fin`) sigue frenando, en cerrado. Así los repasos de las 15:10 a las 23:10 UTC no frenan un relámpago que ya terminó.
- Si no hay corrida `ok` de `promos_meli` del día, no se inventa nada: decide como hoy y `estado_vivo` (B1) frena la escritura. Si David acepta una promoción entre las 12:58 y las 13:10 UTC, la lectura del día no la ve y B1 la frena en vivo.
- El diseño se corrige en las secciones 5, 7 y 10: el motor de precios sí lee `promo_observacion` de MeLi, solo para frenar.

### B3. Cierre con `ilegible`

- `cerrar_por_observacion` vive en `app/precio/cambios.py:624` y es común; usa `MercadoMeli.observado`. El arreglo va en `observado`: si la última observación en la ventana del cambio tiene `precio_original_estado == 'ilegible'`, devuelve `None`. El cambio queda en `intactos` antes de la comparación (`cambios.py:642`), sin evaluar `confirmado`, `no_confirmado` ni `sin_efecto`, hasta una lectura legible.

### Matriz de fallos (PR B)

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacío o incompleto | Pieza vecina caída | Modo, cierre del día, reinicio | Prueba |
|---|---|---|---|---|---|---|---|
| `GET /seller-promotions/items/{id}` en `estado_vivo` | Por publicación, justo antes de escribir: es el último momento en que se puede ver la promoción | `ClienteMeli` reintenta (3); después `PrecioVivoAusente` → el cambio queda `error`, igual que hoy | `ReputacionError` → `PrecioVivoAusente`; no marca nada como perdido | 404 → sin ofertas. Lista vacía → sin promoción. `status` nulo o desconocido → promoción (falla en cerrado). Respuesta que no es lista o 400 → `PrecioVivoAusente` | — | Sin estado propio | `test_estado_vivo_meli_deal_started_es_promocion`, `..._pending_es_promocion`, `..._status_desconocido_frena`, `..._404_sin_ofertas`, `..._lista_vacia_no_es_promocion`, `..._respuesta_ilegible_frena`, entrando por `MercadoMeli.estado_vivo`; y `test_aplicar_meli_con_deal_vivo_salta`, entrando por `app.precio.cambios.aplicar` con transporte falso |
| `promo_observacion` en `insumos` | Por publicación y día: la decisión es diaria | No hay red | No aplica | Sin corrida `ok` del día → decide como hoy, B1 frena | Ingesta de promociones caída → igual | Repasos de la tarde: una oferta con `fin` pasado no frena. Ingesta (12:58) y corrida principal (13:10) no se pisan | `test_insumos_meli_promo_activa_no_evalua`, `..._relampago_terminado_no_frena` (siembra **las dos** filas, como `meli.py`: `por_promocion` con `fin` pasado y `por_publicacion` con `fin = NULL`), `..._sin_corrida_promos_decide_como_hoy`, entrando por `MercadoMeli.insumos` |
| Cierre por observación | Por cambio: se cierra contra la lectura del día del cambio | No hay red | No aplica | `ilegible` → `observado` devuelve `None` → el cambio queda intacto | Catálogo sin lectura → intacto, como hoy | Se reintenta en el cierre siguiente | `test_cierre_meli_ilegible_enviado_queda_intacto` y `test_cierre_meli_ilegible_error_no_sin_efecto`, entrando por `cerrar_por_observacion(conn, MercadoMeli(...), hoy)` |

Costo: 1 GET más por escritura real de MeLi (no por decisión). Hoy el motor está en `shadow`, así que en producción no cambia el número de llamadas.

### Comprobación en vivo: `despliegue/b.sh` (solo lectura)

Pasa si:
- dentro del contenedor, `MercadoMeli.estado_vivo` (vitrina de solo lectura, solo con lector) sobre 1 publicación activa sin promoción vigente en `v_promo_vigente` devuelve `en_promocion=False`, y la lectura de promociones respondió (solo GET);
- la corrida principal siguiente del motor de precios (13:10 UTC) con `iniciada_at` posterior al despliegue queda `estado = 'cerrada'` con `decisiones > 0`, y su **total** de decisiones está dentro de `max(±10 %, ±5)` de la mediana de las 7 corridas principales anteriores. El desglose por `resultado` y por `en_promocion` se imprime como evidencia (cotejado contra `v_promo_vigente`), pero no decide: `mantener` y `no_evaluado` oscilan solos más de 10 % en la serie real (`ola2-p2-p3.md:304-334`). Esta es la única comprobación que espera una corrida programada, porque dispararla a mano agrega una corrida de un job que mueve dinero.

---

## PR C. Detalles de lectura, simulador e ingesta

- **Simulador:** `simula()` comprueba que `listing_id` sea de la plataforma pedida y que la moneda de la cuenta sea la de la plataforma; si no, 422. Además `evaluacion.evaluar()` levanta `ValueError` si `base.moneda != oferta.moneda` (Regla 4 en todos los llamadores). `carga_promociones` atrapa ese error por fila y la pinta sin cuenta («Sin precio para calcular esta opción»), para que una fila rara no tumbe la pantalla con los botones dentro; prueba entrando por `carga_promociones`. No se crea un motivo nuevo de `sin_datos`, porque `app/etiquetas.py` está en su techo.
- **Límite de 200:** si la plataforma tiene más cuentas frescas que `LIMITE_SIMULADOR`, la pantalla dice «mostrando 200 de N». El límite se queda.
- **Símbolo `$`:** `promociones.js` pinta los montos con `$` con un formato propio de la pantalla (sin `"$—"` en los nulos). `Orbit.dinero` no cambia, porque lo usan otras 6 pantallas.
- **`amazon.py` y `meli.py`:** el cliente se crea dentro del `try` que sella la corrida, con `lector = None` antes del `try` y `llamadas = lector.llamadas if lector is not None else 0` en los `except`. Un fallo de credenciales al crear el cliente (`SpapiAuthError` en Amazon, `ReputacionError` en MeLi) se convierte en `PromosAmazonError` / `PromosError`, igual que un 401/403: la corrida queda sellada `ok=false` con su motivo, `ingesta_promos` devuelve `ResultadoPromos(ok=False)` y `__main__` devuelve 1, para que `cron-avisa` avise.
- **`_monto_moneda`:** devuelve la moneda tal como llega (no `None` cuando no es MXN ni USD). Una oferta con moneda distinta a la del mercado va a `rows_skipped` con motivo `moneda_distinta`.
- **`store.insertar`:** devuelve `(escritos, duplicadas)`. `meli.py` y `amazon.py` suman `duplicadas` a `rows_skipped` con motivo `duplicada` antes de sellar la corrida. `clave_oferta` no cambia.
- **`get_lista`:** limpia `ultimo_estado` y `ultimo_retry_after` antes de validar la ruta.
- **Diseño 6.4:** se corrige el texto «3 estados» por lo que hace el código (sin filtro por estado).

### Matriz de fallos (PR C)

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacío o incompleto | Pieza vecina caída | Reinicio a la mitad | Prueba |
|---|---|---|---|---|---|---|---|
| Creación del cliente de Amazon y MeLi | Por corrida | — | Sin credenciales o pase rechazado: corrida sellada `ok=false` con motivo, código 1, nada marcado como perdido | — | — | La corrida queda sellada; la siguiente arranca limpia | `test_amazon_sin_credenciales_sella_la_corrida` y `test_meli_sin_credenciales_sella_la_corrida`, entrando por `app.promos.amazon.ingesta_promos` y `app.promos.meli.ingesta_promos` |
| `store.insertar` | Por oferta y corrida | — | — | Duplicadas contadas en `rows_skipped` con motivo | Base caída → corrida `ok=false` | Igual que hoy | `test_store_cuenta_duplicadas`, entrando por las dos `ingesta_promos` |
| `get_lista` | Por publicación | Igual que hoy | Igual que hoy | Ruta fuera de contrato: estado limpio, la fila va a `rows_skipped` y la corrida sigue | — | — | `test_get_lista_ruta_invalida_no_lee_estado_viejo`, entrando por `app.promos.meli.ingesta_promos` con transporte falso y `dormir=lambda _: None` (los 3 intentos de `LectorMeli._lista` siguen; solo suman espera) |
| Moneda del precio fijo de Amazon (`_monto_moneda`) | Por oferta: cada precio trae su moneda | Igual que hoy | Igual que hoy | Moneda distinta a `moneda_de(plataforma)` (incluso fuera de MXN/USD) → `rows_skipped` con `moneda_distinta`, sin fila en `promo_observacion`. Moneda bien con monto nulo o inválido → igual que hoy | — | — | `test_amazon_moneda_distinta_va_a_rows_skipped`, entrando por `app.promos.amazon.ingesta_promos` con transporte falso |
| Simulador | Por consulta, solo lectura | — | — | Producto de otra plataforma o moneda distinta: 422 | Sin cuenta fresca: `sin_datos`, como hoy | Sin estado | `test_simula_rechaza_producto_de_otra_plataforma`, entrando por `GET /api/promos/simulador` |

### Comprobación en vivo: `despliegue/c.sh` (solo lectura)

Pasa si:
- `GET /api/promos/simulador` con un `listing_id` de MeLi y `plataforma=amazon_us` responde 422 (es un GET de solo lectura);
- las corridas `promos_meli`, `promos_amazon_mx` y `promos_amazon_us` posteriores al despliegue terminan `ok` (MeLi se dispara en el despliegue con `python -m app.promos ingest --platform meli`, que es solo lectura; Amazon igual con `--platform amazon_mx` y `amazon_us`);
- `rows_skipped` tiene motivo en toda fila que lo cuente (el CHECK `ingest_run_skip_explicado` ya lo exige).

---

## S8. Sonda de solo lectura: descuentos en pedidos de Mercado Libre

**Para qué:** saber cómo aparece en un pedido lo que pone Mercado Libre en una promoción compartida, para medir el reembolso en vez de suponerlo (diseño, sección 11, punto 3).

- `docs/evidencia/promociones-02/sonda-descuentos-meli.py`, corrida dentro de `orbit-app-1` con un GET propio de solo lectura (`httpx` y el pase del bridge, como S5 y S7; ver abajo por qué no `ClienteMeli`).
- Toma los `order_id` de las ventas de MeLi de los últimos 120 días desde `ledger_event` (`kind = 'sale'`, hoy unas 256), con `orbit_read`. No llama a `/orders/search`, para no traer datos del comprador.
- Para cada pedido: `GET /orders/{id}/discounts`, a 1 llamada por segundo.
- Salida en `sonda-descuentos-meli.out.txt`, sin datos personales:
  - cuántos pedidos traen descuentos;
  - las llaves de la respuesta y, por cada descuento, el tipo de promoción y cómo se reparte el monto (vendedor y plataforma), con montos y sin códigos de cupón;
  - los `order_id` solo de los pedidos con descuento (no son datos personales);
  - si `/orders/{id}/discounts` responde objeto o lista. `ClienteMeli.get` solo acepta objeto y `get_lista` solo la ruta de promociones, así que la sonda hace su propio GET con `httpx` y el pase del bridge (`MeliCredentials.from_secrets_dir()`), como S5 y S7, sin tocar `ClienteMeli`;
  - para cada pedido con un descuento compartido, sus filas `sale`, `fee` y `withholding` de `ledger_event` (con `orbit_read`), para ver si la comisión y las retenciones se cobraron sobre el precio pagado o sobre precio + reembolso. Esa es la pregunta abierta del diseño (sección 11, punto 3).
- **Resultado y siguiente paso:**
  - Si hay al menos un pedido con descuento compartido y el reparto y su base fiscal son legibles: el contrato queda sellado. El coordinador lo reporta en el cierre y PR D se escribe como adenda de plan propia (no entra en este encargo sin ella).
  - Si hay descuentos, pero ninguno compartido: la forma queda sellada para cuando llegue el primero; el supuesto se queda.
  - Si no hay ningún pedido con descuento: la sonda queda como evidencia y el supuesto conservador se queda en la pantalla. Se reabre con un encargo nuevo cuando David acepte la primera promoción compartida.
  - Este plan autoriza hasta S8.
- Fallos: 429/5xx → la sonda reintenta 3 veces con espera creciente (y respeta `Retry-After`) y sigue con el siguiente pedido, contando los fallidos. 401/403 → se detiene sin concluir nada. 404 en `/discounts` → «sin descuentos» para ese pedido, contado aparte.

---

## Escrituras a plataformas

**Ninguna.** Este encargo no manda POST, PUT, PATCH ni DELETE a Mercado Libre ni a Amazon. S8 y todas las comprobaciones son de solo lectura. Los botones siguen encendidos, y cada aceptación, salida o precio rebajado real sigue siendo un clic de David. No se cambia `precio_modo_global` ni `promos_escritura`.

## Auditoría del conjunto y despliegue por olas

- Antes de cada ola, un modelo distinto al implementador audita el diff acumulado contra la base, con la política de rondas (3 + 1 relevo; un P0/P1 abierto deja el PR en Draft y se sigue con la tarea independiente siguiente).
- **Olas:**
  1. A y B (`a.sh`, `b.sh`).
  2. C y S8 (`c.sh` y la salida de la sonda).
- Si una comprobación falla, la ola se detiene y se aplica «Marcha atrás».
- La parte de `b.sh` que espera la corrida de las 13:10 UTC corre en paralelo y no frena la ola 2: C y S8 no dependen de B. Si falla, se revierte solo B.

## Revisión

Revisión independiente contra la matriz de fallos con Gemini 4 Neon XHigh, tope de 3 rondas. Las rondas están en `docs/evidencia/promociones-02/revisiones/`.

- **Ronda 1: CAMBIOS REQUERIDOS, 12 P1 y 5 P2.** Se verificaron contra el código y se incorporaron todos:
  1. `crea_aceptar_amazon` rechazaba una huérfana antes de poder cerrarla → orden fijo y `_SQL_ACEPTAR_ABIERTO` sin `pendiente` (A4).
  2. «Salir» de MeLi confiaba en el `tipo` del cuerpo y podía mandar un DELETE no sellado → el tipo sale de la observación, una sola fuente (`se_puede_aplicar`) y tres candados (A2).
  3. «Salir» de Amazon en «Corriendo ahora» habría alcanzado cupones y ofertas → solo filas `amazon_listings` (A8).
  4. Referencia de MeLi con `ilegible` caía al precio rebajado → `SinReferencia`; la pantalla usa la misma función (decisión 2, A1).
  5. `CheckViolation` atrapado sobre todo el INSERT y `actor` en blanco → solo alrededor del cierre de huérfana; `actor.strip()` con 422 (A5, A7).
  6. B3 apuntaba a una función inexistente → el arreglo va en `MercadoMeli.observado` (B3).
  7. `estado_vivo` con `status` desconocido o 404, e `insumos` sin filtro de `fin` → vocabulario cerrado, 404 = sin ofertas, consulta exacta (B1, B2).
  8. `b.sh` con criterio por `resultado` y columna inexistente → total de decisiones con `max(±10 %, ±5)`, `estado = 'cerrada'` y corrida posterior al despliegue.
  9. Cambiar `clave_oferta` rompía la fusión de DEAL → solo se cuentan duplicadas, en las dos ingestas (PR C).
  10. Cliente dentro del `try` sin `lector = None`, y un motivo nuevo rompía el techo de `etiquetas.py` → `lector = None` y simulador con 422 en vez de motivo nuevo (PR C).
  11. S8 no medía la base fiscal y PR D no tenía matriz → S8 cruza `ledger_event`; PR D sale del plan y va con adenda propia.
  12. El candado AST en todo `app/` estaba mal especificado → pasa a «No aplica» con su razón (defensa hipotética; el candado de importador protege la puerta).
  - P2: retorno de `_sella` (A6), anclas de `a.sh` y A8, Ola 2 #10 ya resuelta, Ola 3 #1 ya validada, `$` sin tocar `Orbit.dinero`, monedas fuera de MXN/USD, chequeo previo a `rollback.sh`, y matriz de PR A con entradas reales y `live → off`.
- **Ronda 2: CAMBIOS REQUERIDOS, 4 P1 y 4 P2.** Neon confirmó resueltas 8 de las 12 correcciones de la ronda 1 y todos los P2. Los nuevos se verificaron y se incorporaron:
  1. La consulta de B2 miraba cada fila por separado y la fila `por_publicacion` (siempre `fin = NULL`) dejaba frenado todo el día un relámpago terminado → agrupada por oferta, como `fusionar()`.
  2. A2 decía a la vez «422 si no coincide» y «se borra `tipo`», y la matriz tenía códigos que no existen → se borra `tipo` del cuerpo, del parámetro y del JS; códigos reales 404/409; `se_puede_aplicar` llega a la plantilla.
  3. `a.sh` exigía «Salir» en cada fila de Amazon y contradecía A8 → solo filas `amazon_listings`.
  4. La matriz de PR C no tenía la frontera de `_monto_moneda` → fila nueva con su prueba.
  - P2: clave `seller_sku` para la referencia de Amazon y 409 por `ListingsViejo`; `revertir_lote` es manual y queda `saltado`; `estado_vivo` solo exige lector y no llama a `get_lista` si ya hay `original_price`; credenciales → `ResultadoPromos(ok=False)`; guarda de moneda en `evaluar()`; los dos manejadores del JS; entradas reales en la matriz de PR A.
- **Ronda 3: CAMBIOS REQUERIDOS, 1 P1 y 3 P2.** Neon confirmó resueltas todas las correcciones de la ronda 2 salvo una, que abrió el P1:
  1. Borrar `tipo` solo de «Salir» rompía «Aplicar», porque el JS arma un solo cuerpo para las dos acciones y `CuerpoAplicar.tipo` es obligatorio → se borra de los dos cuerpos, con prueba del cuerpo real del JS (A2). Verificado contra `app/api_promos_write.py:52` y `app/static/js/promociones.js:164`.
  - P2: mismo texto del aviso en la decisión 3, A2 y `a.sh`; UPDATE filtrado al marcar `superada`; `dormir` en la prueba de `get_lista`.
- **Relevo con contexto limpio (Claude Fable, política de 3 rondas + 1 relevo): APROBADO, sin P0/P1** (`docs/evidencia/promociones-02/revisiones/relevo-fable.md`). Confirmó completo el arreglo de la ronda 3, todas las transiciones de `promo_accion` permitidas para el rol que las corre, ninguna escritura a plataformas ni cambio de modo, techos respetados y ninguna comprobación que falle en falso. Sus 9 notas P2 se incorporaron:
  - F-01 formulario sin referencia y `a.sh` sin DEAL; F-02 `carga_promociones` no se cae por una fila; F-03 la espera de `b.sh` no frena la ola 2; F-04 y F-05 razones y texto de reintento escritos; F-06 «Salir» justo después de «Aplicar» (A9 nuevo); F-07 frase de la reversa y ficha de `verify-orbit`; F-08 el 400 se decide antes de encender el motor en MeLi; F-09 S8 hace su propio GET.
