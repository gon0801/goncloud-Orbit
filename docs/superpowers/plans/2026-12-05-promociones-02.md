# Plan de implementación: PROMOCIONES 02 (pendientes de PROMOCIONES 01)

- **Pedido de David (2026-12-05):** convertir en el siguiente encargo las mejoras que dejaron las auditorías de PROMOCIONES 01.
- **Diseño que manda:** [docs/superpowers/specs/2026-12-04-promociones-01-design.md](../specs/2026-12-04-promociones-01-design.md) (v7). Este plan no lo rehace: corrige lo que el uso real y las auditorías mostraron. Si un punto choca con el diseño, este plan lo dice y corrige el diseño en el mismo PR.
- **Fuentes de los pendientes:** los informes de auditoría de Opus de las olas 2 a 5 (copiados en `docs/evidencia/promociones-02/auditorias-promociones-01/`) y las notas de cierre del coordinador.
- **Base verificada (2026-12-05):** `origin/master` `6be88676`; producción en `f705e0cd` (solo cambia un documento de evidencia).
  - Última migración: `0110_promociones01_acciones.sql`. Este plan usa la 0111 y, solo si la sonda S8 la justifica, la 0112.
  - `app/promos/acciones.py` tiene **899 líneas** (`MAX_LINEAS_MODULO = 900`): antes de sumarle nada se parte (PR A, paso 0).
  - Estado en producción: `promos_escritura = {meli: live, amazon_mx: live, amazon_us: live}`, `precio_modo_global = shadow`, `promo_accion` con 0 filas.

## Qué cambia

Los botones de promociones ya escriben en Mercado Libre y Amazon. Este encargo los vuelve más seguros ante un error de dedo y ante fallos de red, hace que el motor de precios vea una promoción de Mercado Libre que esté corriendo, y cierra los detalles chicos de las auditorías. Además, intenta medir cuánto devuelve Mercado Libre en una promoción compartida, para dejar de suponerlo.

## Decisiones por defecto (David puede cambiarlas sin rehacer el plan)

1. **Tope de descuento: 30 %** sobre el precio de referencia, igual en las tres plataformas. Vive en una sola constante, `TOPE_DESCUENTO`, en `app/promos/modelo.py`, y la pantalla lo muestra.
2. **Precio de referencia del tope:**
   - Amazon: el `our_price` de la última lectura de Listings (la misma que ya exige `valida_clic_aceptar`, tope 36 h).
   - Mercado Libre: el `precio_original` del catálogo si la publicación ya está `con_original`; si no, su `precio`. Es la última fila de `meli_publicacion_observation` de 36 h o menos.
   - Sin referencia legible no se aplica (falla en cerrado).
3. **Mercado Libre: «Aplicar» y «Salir» solo para DEAL**, el único tipo sellado por S5. Los demás tipos dicen «Acéptala o sal desde el panel de Mercado Libre» y el servidor los rechaza. Se abren después, uno por uno, con su propia sonda.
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
| Ola 4 #8 | Candado AST de POST/DELETE solo en `app/meli/` | **PR A** (A9) |
| Ola 4 #6 | Matriz dice `enviada_sin_acuse` sin cuerpo; el código sigue lo sellado | **PR A** (corrige el texto del diseño) |
| Ola 4 #10 | Prueba de la reversa no evalúa la sonda | **PR A** (A7, la prueba de la 0111 sí la evalúa; se corrige también la de la 0110) |
| Cierre #2 | `GET /items` no muestra `original_price` durante un DEAL | **PR B** (B1, B2) |
| Ola 2 #8 | En MeLi una promoción programada no cuenta como `en_promocion` | **PR B** (B1, B2) |
| Ola 2 #6 | Cierre de MeLi con `precio_original_estado = ilegible` compara contra la venta | **PR B** (B3) |
| Ola 3 #5 | Simulador acepta un producto de otra plataforma | **PR C** |
| Ola 3 #7 | Simulador cortado en 200 productos | **PR C** (aviso «mostrando 200 de N»; «Salir» ya no depende de él tras A8) |
| Ola 3 #6 | Montos sin `$` en el simulador | **PR C** |
| Ola 3 #3 | Corrida de Amazon abierta sin sellar si faltan credenciales | **PR C** |
| Ola 3 #4 | `_monto_moneda` descarta la moneda | **PR C** |
| Ola 2 #1 | `ON CONFLICT DO NOTHING` no cuenta duplicados | **PR C** |
| Ola 2 #2 | `get_lista` lee un `ultimo_estado` viejo | **PR C** |
| Ola 2 #10 | `test_put_solo_en_write_client` falla en `master` | **PR C** (se comprueba primero; si falla, el candado se alinea con `app/ads/write.py`, que es la puerta de Ads) |
| Ola 2 #9 | Texto del diseño 6.4 («3 estados») | **PR C** (corrige el texto) |
| Cierre #3 | Base real del reembolso de una co-fondeada | **S8** y, si la sonda lo justifica, **PR D** |
| Ola 2 #7 | Amazon: sin ingesta de Listings del día, `en_promocion = False` | No aplica: `estado_vivo` relee Listings antes de escribir y salta. Cambiar el criterio de decisión del motor pide su propio diseño (afecta la compuerta de movimiento masivo). |
| Ola 5 #4 | La reversa no ata `marketplace_id`/`currency`/`audience` a la plataforma | No aplica: defensa hipotética; el cuerpo siempre lo arma `construir_cuerpo_merge` y quitar es la dirección segura. |
| Ola 5 #5 | Cierre compara `start_at` exacto | No aplica: solo cambia la etiqueta (`observada_no_activa`), sin dinero, y un nuevo «Aplicar» lo frena `vigente_o_futuro`. |
| Ola 4 #9 | Acción efectiva sin fecha de cierre si la oferta desaparece | No aplica: se corrige sola cuando la oferta reaparece; no bloquea clics (A4 cubre el bloqueo). |
| Ola 5 #3, Ola 2 #3/#4/#5, Ola 3 #1/#2, Cierre (umbral de `p2.sh`) | Scripts de comprobación de olas ya cerradas | No aplica: esos scripts no se vuelven a correr. Los scripts nuevos de este plan llevan el margen absoluto desde el inicio. |

## PRs en orden de aterrizaje

| PR | Qué | Depende de | Ola | Toca la interacción |
|---|---|---|---|---|
| **A** | Clic seguro: tope, solo DEAL, centavos, huérfanas y reintento de «Salir», `actor` (0111), «Salir» de Amazon en «Corriendo ahora» | — | 1 | Sí |
| **B** | El motor ve las promociones de Mercado Libre | — | 1 | No |
| **C** | Detalles de lectura, simulador e ingesta | A integrado (comparten `lectura.py` y la plantilla) | 2 | Sí (textos del simulador) |
| **S8** | Sonda de solo lectura: descuentos en pedidos de Mercado Libre | — | 2 | No |
| **D** | Lectura diaria del reembolso real (solo si S8 sella el contrato) | S8 sellada | 3 | Sí (texto del supuesto) |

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

- **PR A antes de la primera fila con `actor`:** `rollback.sh` (código + reversa de la 0111).
- **Después:** `git revert` del PR y `desplegar.sh`; la 0111 se queda (columna opcional, el código anterior no la lee).
- **PR B, C y D:** `git revert` y `desplegar.sh`. La 0112 de D, si existe, sigue la regla de la 0111.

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
- `crea_aceptar` (MeLi) y `crea_aceptar_amazon` llaman a las dos **antes** del INSERT, después de validar el modo. Las excepciones salen como `PrecioFueraDeRango` → HTTP 422 con el texto en español.
- Pantalla: cada formulario de «Aplicar» muestra, mientras se escribe el precio, «X % de descuento sobre $referencia» y el tope. El botón queda deshabilitado en el navegador fuera del tope, pero quien manda es el servidor.

### A2. Mercado Libre: solo DEAL

- `crea_aceptar` y `crea_salir` rechazan con `AccionNoPermitida` todo tipo distinto de `DEAL`: «este tipo de promoción todavía no se puede aplicar desde Orbit; hazlo desde el panel de Mercado Libre».
- La plantilla no pinta los botones para esos tipos y muestra ese texto. La constante `TIPOS_ESCRIBIBLES_MELI = ("DEAL",)` vive en `modelo.py`.

### A3. Centavos de Mercado Libre antes del INSERT

- `crea_aceptar` exige `precio == precio.quantize(Decimal("0.01"))` antes del INSERT, con el mismo mensaje que `_texto_precio`.

### A4. Huérfanas y reintento de «Salir»

- Una función común `_prepara_oferta(conn, plataforma, promo_ref, clave_oferta, externo, accion, momento)` corre dentro de la transacción del INSERT, en los cuatro `crea_*`:
  1. Busca **cualquier** `pendiente` de la oferta (no solo de `aceptar`). Si tiene menos de 5 min → `EsperandoConfirmacion` (409). Si tiene 5 min o más → la cierra `terminada_sin_observar` (transición ya permitida a `app_admin`).
  2. Solo para `salir`: si la última `salir` de la oferta está `enviada_sin_acuse`, la marca `superada` (transición `enviada_sin_acuse → superada` ya permitida a `app_admin` en la 0110) y deja insertar el nuevo `salir`. «Salir» es idempotente en las dos plataformas (DELETE de MeLi y `merge` con `null` de Amazon), así que reintentar no tiene costo.
  3. Para `aceptar` no hay reintento automático: un `aceptar` `enviada_sin_acuse` sigue bloqueando otro «Aplicar» hasta la lectura (protege contra un doble descuento).
- El diseño, sección 8, se corrige con estas dos reglas.

### A5. `CheckViolation` en el límite de 5 min

- En los cuatro `crea_*`, `psycopg.errors.CheckViolation` del trigger de huérfanas se traduce a `EsperandoConfirmacion` (409, «espera unos segundos y vuelve a intentar»), no a 500.

### A6. `_sella` revisa `rowcount`

- `_SQL_SELLO` ya filtra `estado = 'pendiente'`. Si `rowcount == 0`, la fila se cerró como huérfana mientras el HTTP volvía: se registra un aviso en el log con `accion_id` y el acuse saneado, y **no** se corre `_SQL_SUPERA_CONTRARIA`. La respuesta de la API dice «la acción se envió pero ya se había dado por perdida; la siguiente lectura confirma el estado».

### A7. `actor` en `promo_accion` (migración 0111)

- `0111_promociones02_actor.sql`: `ALTER TABLE promo_accion ADD COLUMN actor text`, con `CHECK (actor IS NULL OR btrim(actor) <> '')`. Las filas anteriores quedan `NULL`.
- El trigger de inmutabilidad suma `actor` a la fila que no se puede cambiar (se reemplaza la función con `CREATE OR REPLACE`, copiando la de la 0110 y agregando la columna en los dos `ROW(...)`).
- `0111_reversa_promociones02_actor.sql`: se niega si hay alguna fila con `actor` no nulo; si no, restaura la función de la 0110 y borra la columna. Su sonda (`actor` existe) vuelve a `f`.
- La API pasa `actor` a los cuatro `crea_*`, que lo guardan en el INSERT.
- Prueba de la reversa: aplica 0111, corre la reversa y **evalúa la sonda** después (`f`). Se corrige igual la prueba de la reversa de la 0110 (Ola 4 #10).

### A8. «Salir» de Amazon en «Corriendo ahora»

- Cada fila de Amazon en «Corriendo ahora» (proyección de Listings con ventana vigente o futura) trae su botón «Salir», que manda a `.../precio-rebajado/salir` con el SKU de la fila. Funciona en `off` y en `live`, como hoy.
- El formulario del simulador conserva su «Salir».

### A9. Candado de POST/DELETE en todo `app/`

- El candado AST que hoy recorre `app/meli/` recorre todo `app/` con la misma lista de puertas permitidas (`app/meli/promo_write_client.py`, la puerta de Amazon y las puertas ya existentes de Ads y precios). Su prueba de «muerde» planta un `httpx.post` en un archivo temporal de `app/` y espera el fallo.

### Matriz de fallos (PR A)

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacío o incompleto | Pieza vecina caída | Cambio de modo, reinicio a la mitad | Prueba |
|---|---|---|---|---|---|---|---|
| Lectura del precio de referencia (base) | Por producto y clic: el tope es de ese precio | No hay red | No aplica | Sin fila de 36 h o precio ilegible → `SinReferencia` → 422, sin INSERT | Ingesta de Listings o catálogo caída → la fila envejece → 422 con «la lectura tiene X h» | No guarda estado | `test_tope_*` (en el límite, por encima, por debajo, moneda distinta, sin referencia), entrando por `crea_aceptar` y `crea_aceptar_amazon` |
| INSERT de la acción (base) | Por oferta | No aplica | No aplica | No aplica | Base caída → 500 sin red tocada | Proceso muere tras el COMMIT → `pendiente`; el siguiente clic tras 5 min la cierra (A4) | `test_huerfana_salir_se_cierra_en_el_clic`, `test_salir_reintenta_tras_sin_acuse`, `test_aceptar_sin_acuse_sigue_bloqueando`, `test_limite_5_min_da_409` |
| HTTP a MeLi o Amazon | Por acción | Igual que hoy: `enviada_sin_acuse`; «Salir» se puede reintentar (A4) | Igual que hoy: `rechazada`, sin reintento | Igual que hoy | — | Fila cerrada como huérfana durante el HTTP → A6 | `test_sello_sobre_huerfana_no_supera` |
| 0111 en despliegue | Una vez | — | — | — | — | Despliegue a medias → `rollback.sh` con la reversa (sin filas con `actor`) | `test_0111_reversa_vuelve_la_sonda_a_f` |

### Comprobación en vivo: `despliegue/a.sh` (solo lectura)

Pasa si:
- la 0111 está aplicada (`actor` existe, booleano `t`) y `promo_accion` no cambió de conteo por el despliegue;
- dentro del contenedor, `python -c` con `valida_tope` rechaza un precio igual a la referencia y uno 31 % abajo, y acepta uno 10 % abajo (función pura, sin base ni red);
- `precio_de_referencia` devuelve una referencia para 1 SKU de Amazon MX y 1 publicación de MeLi activos (lectura con `orbit_read`);
- `GET /promociones?plataforma=meli` responde 200: los DEAL tienen «Aplicar» con el texto del tope, y una invitación no DEAL (hoy la lectura trae 71 `PRICE_DISCOUNT` y 59 `LIGHTNING`, todas candidatas) muestra «hazlo desde el panel»;
- `GET /promociones?plataforma=amazon_mx` responde 200 con el texto del tope. Si «Corriendo ahora» tiene filas, cada una trae «Salir»; si no tiene (hoy), el caso con filas lo cubre `orbit-verify`.

---

## PR B. El motor ve las promociones de Mercado Libre

**Por qué:** en S5, con el DEAL `started`, `GET /items/MLM1890586139` devolvió `price=1189` y `original_price=None` (`docs/evidencia/promociones-01/sonda-meli-escritura.out.txt`). `estado_vivo` y `insumos` de MeLi solo miran `original_price`, así que hoy el motor **no** ve un DEAL corriendo. No hace daño porque el motor está en `shadow`; antes de encenderlo en MeLi tiene que verlo (C2 del diseño).

### B1. `estado_vivo` de MeLi

- Además de `GET /items/{id}`, lee `get_lista("/seller-promotions/items/{id}", {"app_version": "v2"})` (ruta ya permitida por la regex de `get_lista` y por `tests/test_arq_precio_m.py`).
- `en_promocion = True` si `original_price` está presente (como hoy) **o** si alguna oferta viene `started` o `pending`. Contar `pending` cierra la asimetría con Amazon (Ola 2 #8): una promoción programada también frena la escritura.
- Si la lectura de promociones falla, `PrecioVivoAusente` (igual que un fallo de `GET /items` hoy).

### B2. `insumos` de MeLi

- Además de `precio_original_estado`, marca `en_promocion` si la última corrida `ok` de `promos_meli` (la de las 12:58 UTC, antes de la corrida de precios de las 13:10) tiene en `promo_observacion` una oferta del item en `activa` o `pendiente`.
- Si no hay corrida `ok` de `promos_meli` del día, no se inventa nada: decide como hoy y `estado_vivo` (B1) frena la escritura. Esto se documenta en el diseño, sección 7.

### B3. Cierre con `ilegible`

- `cerrar_por_observacion` de MeLi: con `precio_original_estado = ilegible` no compara contra el precio de venta. El cambio queda sin cerrar hasta una lectura legible (no se marca `no_confirmado`).

### Matriz de fallos (PR B)

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacío o incompleto | Pieza vecina caída | Modo, cierre del día, reinicio | Prueba |
|---|---|---|---|---|---|---|---|
| `GET /seller-promotions/items/{id}` en `estado_vivo` | Por publicación, justo antes de escribir: es el último momento en que se puede ver la promoción | `ClienteMeli` reintenta (3); después `PrecioVivoAusente` → `sin_precio_vivo`, igual que hoy | `ReputacionError` → `PrecioVivoAusente`; no marca nada como perdido | Lista vacía → sin promoción. Respuesta que no es lista → `PrecioVivoAusente` (falla en cerrado) | — | Sin estado propio | `test_estado_vivo_meli_deal_started_es_promocion`, `..._pending_es_promocion`, `..._lista_vacia_no_es_promocion`, `..._lista_ilegible_frena`, entrando por `MercadoMeli.estado_vivo` y por `_ejecutar_cas` |
| `promo_observacion` en `insumos` | Por publicación y día: la decisión es diaria | No hay red | No aplica | Sin corrida `ok` del día → decide como hoy, B1 frena | Ingesta de promociones caída → igual | Ingesta y corrida de precios no se pisan: 12:58 vs 13:10 | `test_insumos_meli_promo_activa_no_evalua`, `..._sin_corrida_promos_decide_como_hoy`, entrando por `insumos` |
| Cierre por observación | Por cambio | — | — | `ilegible` → no cierra | — | — | `test_cierre_meli_ilegible_no_marca_no_confirmado` |

Costo: 1 GET más por escritura real de MeLi (no por decisión). Hoy el motor está en `shadow`, así que en producción no cambia el número de llamadas.

### Comprobación en vivo: `despliegue/b.sh` (solo lectura)

Pasa si:
- dentro del contenedor, `MercadoMeli.estado_vivo` sobre 1 publicación activa sin promoción devuelve `en_promocion=False`, y la lectura de promociones respondió (solo GET);
- la corrida programada siguiente del motor de precios (13:10 UTC) termina `ok` y su conteo por `resultado` está dentro de ±10 % del promedio de las 7 corridas anteriores, con un margen absoluto de 5 decisiones para evitar el falso rojo de una serie chica. Esta es la única comprobación que espera una corrida programada, porque dispararla a mano agrega una corrida de un job que mueve dinero.

---

## PR C. Detalles de lectura, simulador e ingesta

- **Simulador:** `simula()` comprueba que `listing_id` sea de la plataforma pedida (422 si no) y `evaluar` rechaza `base.moneda != oferta.moneda` con `sin_datos("moneda_distinta")`.
- **Límite de 200:** si la plataforma tiene más cuentas frescas que `LIMITE_SIMULADOR`, la pantalla dice «mostrando 200 de N». El límite se queda.
- **Símbolo `$`:** el JS usa el mismo formato que la plantilla (`dinero_miles_ui`), con `$`.
- **`amazon.py`:** `SpapiClient(...)` se crea dentro del `try` que sella la corrida; sin credenciales, la corrida queda `ok=false` con su motivo.
- **`_monto_moneda`:** conserva la moneda; una oferta con moneda distinta a la del mercado va a `rows_skipped` con motivo `moneda_distinta`.
- **`store.insertar`:** cuenta las filas absorbidas por `ON CONFLICT DO NOTHING` en `rows_skipped` con motivo `duplicada`. Dos `PRICE_DISCOUNT` del mismo item sin `ref_id` llevan su inicio en `clave_oferta`, para que no colapsen en una fila.
- **`get_lista`:** limpia `ultimo_estado` y `ultimo_retry_after` antes de validar la ruta.
- **`test_put_solo_en_write_client`:** se corre en `master`. Si falla, el candado se alinea con la puerta de Ads (`app/ads/write.py`) y la prueba queda en verde; si pasa, se anota «ya estaba corregido».
- **Diseño 6.4:** se corrige el texto «3 estados» por lo que hace el código (sin filtro por estado).

### Matriz de fallos (PR C)

| Frontera | Qué pasa ante fallo | Prueba |
|---|---|---|
| Promotions API (`amazon.py`) | Sin credenciales: corrida `ok=false` con motivo, cerrada; `cron-avisa` avisa por el código 1 | `test_amazon_sin_credenciales_sella_la_corrida`, entrando por `app.promos.amazon.ingesta_promos` |
| Ingesta de MeLi (`store`) | Duplicados contados con motivo; nada se pierde sin rastro | `test_store_cuenta_duplicadas` |
| `get_lista` | Ruta fuera de contrato: estado limpio, la fila va a `rows_skipped` y la corrida sigue | `test_get_lista_ruta_invalida_no_lee_estado_viejo`, entrando por `LectorMeli` |
| Simulador | Producto de otra plataforma: 422; moneda distinta: `sin_datos` | `test_simula_rechaza_producto_de_otra_plataforma` |

### Comprobación en vivo: `despliegue/c.sh` (solo lectura)

Pasa si:
- `GET /api/promos/simulador` con un `listing_id` de MeLi y `plataforma=amazon_us` responde 422 (es un GET de solo lectura);
- las corridas `promos_meli`, `promos_amazon_mx` y `promos_amazon_us` posteriores al despliegue terminan `ok` (MeLi se dispara en el despliegue con `python -m app.promos ingest --platform meli`, que es solo lectura; Amazon igual con `--platform amazon_mx` y `amazon_us`);
- `rows_skipped` tiene motivo en toda fila que lo cuente (el CHECK `ingest_run_skip_explicado` ya lo exige).

---

## S8. Sonda de solo lectura: descuentos en pedidos de Mercado Libre

**Para qué:** saber cómo aparece en un pedido lo que pone Mercado Libre en una promoción compartida, para medir el reembolso en vez de suponerlo (diseño, sección 11, punto 3).

- `docs/evidencia/promociones-02/sonda-descuentos-meli.py`, corrida dentro de `orbit-app-1` con `ClienteMeli` (solo GET).
- Toma los `order_id` de las ventas de MeLi de los últimos 120 días desde `ledger_event` (`kind = 'sale'`, hoy unas 256), con `orbit_read`. No llama a `/orders/search`, para no traer datos del comprador.
- Para cada pedido: `GET /orders/{id}/discounts`, a 1 llamada por segundo.
- Salida en `sonda-descuentos-meli.out.txt`, sin datos personales:
  - cuántos pedidos traen descuentos;
  - las llaves de la respuesta y, por cada descuento, el tipo de promoción y cómo se reparte el monto (vendedor y plataforma), con montos y sin códigos de cupón;
  - los `order_id` solo de los pedidos con descuento (no son datos personales).
- **Resultado y siguiente paso:**
  - Si hay al menos un pedido con descuento y el reparto es legible: el contrato queda sellado y sigue **PR D**.
  - Si no hay ningún pedido con descuento: la sonda queda como evidencia, el supuesto conservador se queda en la pantalla y PR D no se hace. El coordinador lo dice en el resumen de cierre. Se reabre con un encargo nuevo cuando David acepte la primera promoción compartida.
- Fallos: 429/5xx → reintento de `ClienteMeli` y la sonda sigue con el siguiente pedido, contando los fallidos. 401/403 → se detiene sin concluir nada. 404 en `/discounts` → «sin descuentos» para ese pedido, contado aparte.

## PR D. Lectura diaria del reembolso real (solo si S8 sella el contrato)

- Migración 0112: tabla `meli_descuento_pedido` (append-only, `money_amount` + `currency`, `ingest_run_id`), con reversa que se niega si hay filas. Suma 1 tabla base: se actualizan `verify/Doctor.md` y `verify/Launch.md` (los vigila `tests/test_schema_docs.py`).
- La ingesta `promos:meli` de las 12:58 lee `/orders/{id}/discounts` de los pedidos nuevos desde la corrida anterior, con la forma sellada por S8.
- `evaluacion.py`: si hay al menos un pedido compartido medido para ese tipo de promoción, usa la proporción medida y la pantalla dice «medido en N pedidos»; si no, conserva el supuesto conservador y su texto.
- Matriz de fallos: la misma de la ingesta de MeLi (reintento, 401/403 detiene sin marcar nada perdido, respuesta ilegible a `rows_skipped`). Prueba de punta a punta entrando por `python -m app.promos ingest --platform meli` con un transporte falso.
- Comprobación en vivo `despliegue/d.sh`: la 0112 aplicada, la corrida de MeLi del despliegue `ok`, y las filas nuevas cuadran con una relectura en memoria de los mismos pedidos.

---

## Escrituras a plataformas

**Ninguna.** Este encargo no manda POST, PUT, PATCH ni DELETE a Mercado Libre ni a Amazon. S8 y todas las comprobaciones son de solo lectura. Los botones siguen encendidos, y cada aceptación, salida o precio rebajado real sigue siendo un clic de David. No se cambia `precio_modo_global` ni `promos_escritura`.

## Auditoría del conjunto y despliegue por olas

- Antes de cada ola, un modelo distinto al implementador audita el diff acumulado contra la base, con la política de rondas (3 + 1 relevo; un P0/P1 abierto deja el PR en Draft y se sigue con la tarea independiente siguiente).
- **Olas:**
  1. A y B (`a.sh`, `b.sh`).
  2. C y S8 (`c.sh` y la salida de la sonda).
  3. D, solo si S8 lo justifica (`d.sh`).
- Si una comprobación falla, la ola se detiene y se aplica «Marcha atrás».

## Revisión

Pendiente: revisión independiente del plan contra la matriz de fallos (Gemini 4 Neon XHigh), con tope de 3 rondas.
