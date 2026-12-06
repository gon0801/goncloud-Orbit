# PROMOCIONES 01: ver las promociones de Mercado Libre y Amazon, calcular si convienen y aplicarlas con aprobación

Estado: **diseño y prototipo, sin código de Orbit** (v7). **APROBADO por el relevo, sin P0/P1.**
**Decisiones de David del 2026-12-04** (sección 13): umbral 10 %; la v2 se aplica desde Orbit (Mercado Libre y precio rebajado de Amazon); sin avisos por Telegram. Por ahora no se implementa. Lo revisó Gemini 4 Neon XHigh en modo adversarial y de solo lectura:
- **Ronda 1:** CAMBIOS REQUERIDOS, con 9 P1 y 2 P2.
- **Ronda 2:** CAMBIOS REQUERIDOS, con 6 P1 y 1 P2.
- **Ronda 3:** la v1 (bloques 0 a 4) queda **sin P0/P1**. Quedaron 2 P1 en la v2 (bloque 7 y `promo_accion`), corregidos en la sección 8 y pasados al relevo que pide la política de rondas.
- **Relevo, Claude Fable 5.2** (contexto limpio, atacando la premisa), ronda 1: `promo_accion` sin P0/P1. Un P1 en el bloque 7: la premisa «`replace` borra lo que no se manda» era falsa. Se comprobó con datos propios y el bloque 7 se rediseñó con `merge`, más chico. Ronda 2: **APROBADO**, sin P0/P1. Sus 5 notas menores ya están incorporadas en el bloque 7 y en la sección 9.

Cada hallazgo se verificó contra el código y se incorporó. La tabla del final dice dónde quedó cada uno.

Datos: sondas de solo lectura del 2026-12-04 con los clientes que Orbit ya tiene en `orbit-app-1`, y lecturas de producción con `orbit_read`.

Evidencia reproducible en `docs/evidencia/promociones-01/`:
1. `extraer.sh` repite las sondas (solo GET) y regenera los CSV, que no se versionan.
2. `listings_descuentos.sh` recorre todas las publicaciones de Amazon en Listings (solo GET, unos 4 minutos).
3. `prototipo.py` aplica el evaluador de la sección 6.2 a las invitaciones reales.
4. Las salidas están en `sonda.out.txt`, `listings_descuentos.out.txt` y `prototipo.out.txt`. Cada número de este documento sale de ahí.

Antecedente: AUTO-08 concluyó que los descuentos que pagó David (10 a 19 %, marzo a mayo de 2026) no subieron la venta de forma medible, y que Mercado Libre pagó el 100 % de los cupones que regaló. Este módulo no repite ese análisis. Muestra cada invitación con su costo real y deja la decisión a la vista.

## 1. Qué pidió David

1. Un módulo que muestre las promociones disponibles de Mercado Libre: todas las campañas a las que lo invitan.
2. Un módulo para hacer descuentos en Amazon: cupones, ofertas y precios rebajados.
3. Todos los permisos de la app de Mercado Libre están activos (David, 2026-12-04). La sonda lo confirma: `seller-promotions` responde 200.

## 2. Hechos medidos

| Hecho | Dato |
|---|---|
| Promociones abiertas en Mercado Libre | 4: `DEAL` «Descuentos Navideños» (se acepta hasta el 2027-01-05 23:59, hora de México), `LIGHTNING` (relámpago), `SMART` «Crece tus ventas» y `PRICE_MATCHING` «Ajuste ganador» (las dos hasta el 2027-03-03) |
| Publicaciones invitadas | Por promoción: 70 a DEAL (71 en la primera sonda del mismo día; Mercado Libre sacó una) y 29 a relámpago; 0 a SMART y 0 a PRICE_MATCHING (las co-fondeadas automáticas). Por publicación, sobre las 71 activas: 70 DEAL, **32** relámpago y 71 `PRICE_DISCOUNT` |
| Las dos lecturas | 3 publicaciones salen como candidatas a relámpago solo en la lectura por publicación. En los 29 relámpagos comunes el `ref_id` es **el mismo** en las dos lecturas. La lectura por publicación devuelve una **lista** |
| `PRICE_DISCOUNT` | Aparece como `candidate` en las 71 publicaciones activas. Es el descuento propio, siempre disponible: no es una invitación |
| Quién paga lo de hoy | **David, el 100 %**. Ninguna fila trae `meli_percentage` |
| Rangos de Mercado Libre | DEAL: de 5 % (mínimo) a 60–80 % según la publicación; sugiere de 10 a 20 %. Relámpago: de 10 % a 80 %, sugiere 15 % y pide un stock mínimo de 5 piezas |
| Promociones corriendo hoy en Mercado Libre | Ninguna: `original_price` es nulo en las 71 activas |
| Evaluación con el precio sugerido | DEAL pide vender de 14 a 43 % más para ganar lo mismo; relámpago, de 24 a 61 % más. Ejemplo: SET-CAR-AZU-CEN-PLA (101 piezas en 180 días) pasa de 1,189 a 980, gana 638.80 → 489.48 por pieza y necesita **31 % más** |
| Evaluación con el descuento mínimo | DEAL al 5 % pide de 6 a 14 % más: 62 de 70 quedan en 10 % o menos. Relámpago al 10 % pide de 15 a 34 % más |
| Si Mercado Libre pusiera la mitad | El mismo DEAL pide 13.2 % más (si el reembolso paga comisión e impuestos) o 7.5 % (si llega limpio). No está comprobado (sección 11) |
| Amazon, conexión de promociones | La v2025-12-01 responde 200 en MX y US con los permisos actuales: **0 promociones** en cualquier estado. Solo tiene 3 GET: **no hay forma de crear, cambiar ni cancelar** cupones u ofertas (modelo oficial `promotions_2025-12-01.json`) |
| Amazon, precios rebajados en Listings | De 428 publicaciones legibles, **21 traen `discounted_price`** (8 MX, 13 US), **todos vencidos**: los pusieron entre 2023-10 y 2024-07. Hoy no hay ninguno vigente ni programado. Esta conexión no los ve como promoción |
| Amazon, forma de `purchasable_offer` | Es una lista por audiencia. 1 publicación de US (WL-WJTK-PE3X) tiene además una entrada `B2B`. 90 SKUs de `listing` dan 404 en Listings |
| Motor de precios | `shadow` global en las 3 plataformas. Último cambio **real** (`aplicado=true`): 2026-11-03 en Amazon MX y 2026-10-31 en Amazon US. Los 14 de Amazon US hasta hoy son virtuales. En Mercado Libre nunca hubo uno |

## 3. Choques con lo que ya existe

Los choques C1 a C5 ya existen aunque este módulo no se construya: David puede aceptar «Descuentos Navideños» hoy desde el panel de Mercado Libre, o poner un precio rebajado en Seller Central. Por eso las guardas son el **bloque 0**.

- **C1. En Amazon, el precio rebajado vigente se ve como precio propio.** `own_listing_price` de Pricing no separa `our_price` de `discounted_price`. Con una oferta vigente, el motor decidiría sobre el precio rebajado, igual que en C2 y C3. **El motor no borra el precio rebajado** al cambiar el de lista, y eso está comprobado:
  - Con el mismo `replace` que solo trae `our_price` (`app/spapi/precio_write.py:74-92`), el motor cambió de verdad LQ-FV4D-DY2I (cambio 19, 2026-10-17, de 1,188.00 a 1,295.86) y QM-UZYQ-YFA8 (cambio 41, 2026-10-31, de 1,889.00 a 2,077.90).
  - Los dos conservan hoy su `discounted_price` de 2024 (`listings_descuentos.out.txt`).
  - La guía de Amazon «Manage purchasable offer» dice que `replace` reemplaza los sub-atributos incluidos y no borra los omitidos, y que `merge` con `null` borra un sub-atributo.
- **C2. El motor tomaría el precio promocional de Mercado Libre como precio de lista.** `precio_vivo` (`app/meli/precio_mercado.py:514`) lee `price`, que con una promoción activa trae el precio con descuento; el de lista viene en `original_price` [docs]. Nadie en `app/` ni en `migrations/` guarda `original_price`.
- **C3. Decisiones falsas y freno de toda la plataforma.**
  1. El catálogo guarda el precio promocional como observado, y S4 calcula un margen falsamente bajo.
  2. `_decidir_pendientes` produce decisiones «subir» falsas, y `_medir_compuerta` las cuenta antes de `_aplicar_pendientes` (`app/precio/corrida.py:679-702`).
  3. Si más de la mitad de las publicaciones entra a un DEAL, salta `movimiento_masivo` y se frena todo `meli/meli`.
- **C4. Frenar en el último momento cuenta como error.** `_ejecutar_cas` hace INSERT `pendiente` + COMMIT y después llama a `escribir` (`app/precio/cambios.py:319-334`).
  - Un acuse no aceptado sella `error` (`:230-233`), y lo mismo pasa con un fallo de `precio_vivo` (`estado_sin_vivo="error"`, `:424`).
  - Cada error alimenta el cortacircuito (`corrida.py:603`): con 5 seguidos se retiene toda la plataforma. Varios días con error activan `freno_por_error`.
- **C5. Los cierres del motor se equivocarían.**
  - `cerrar_por_observacion` compara contra un solo precio (`ObservacionPricing`, `tipos.py:452`). Si en medio arranca una promoción, sella `no_confirmado` y la publicación queda frenada.
  - `cerrar_huerfanas` usa `mercado.precio_vivo(unidad)` (`cambios.py:577`), que en Mercado Libre trae el precio promocional, y sella `huerfana_sin_patch`.
- **C6 (descartado). La entrada B2B de Amazon.** Cada oferta de `purchasable_offer` se identifica por `marketplace_id`, `currency` y `audience`, así que un parche con `audience: ALL` no toca la entrada `B2B` [docs de Amazon; WL-WJTK-PE3X, el único SKU con B2B, nunca tuvo un cambio del motor].

## 4. Sistemas que toca

| Sistema | Archivo | Qué cambia |
|---|---|---|
| Catálogo MeLi | `app/meli/catalogo.py`, `meli_publicacion_observation` | `precio_original` y su estado (migración 0108) |
| Listings Amazon | `app/spapi/listings.py`, `spapi_listing_estado_observation` | Pide también `attributes`; guarda `our_price` y las ventanas de `discounted_price` (0108) |
| Motor de precios | `app/precio/corrida.py`, `cambios.py`, `puerto.py`, `tipos.py`, `compuerta_io.py`, `app/precio_avisos.py`, `app/etiquetas.py` | La señal `en_promocion` entra por `Vitrina`; `Mercado.estado_vivo`; cierres con precio de lista |
| Margen | `app/estimacion_reader.py` (único dueño de `componentes`) | Nuevo lector por lote `leer_cuentas_para_promos`, con 48 h de frescura |
| Lectura de MeLi | `app/meli/client.py` | `get_lista` angosto (ruta `^/seller-promotions/items/MLM\d+$`, todos los elementos son objetos, actualiza `ultimo_estado` y `ultimo_retry_after`); `get()` sigue igual |
| Lectura de Amazon | `app/spapi/client.py` | 3 rutas GET de promociones en `validar_get` |
| Ingesta | `ingest_run` | Una corrida por plataforma y día |
| Avisos | — | No se usan (decisión 3) |
| Configuración (v2) | `app/config_write.py` | Modo de la escritura de promociones |
| Escritura (v2) | puerta nueva `MeliPromoWriteClient`; bloque 7: un PATCH `merge` propio por `write_client` (el cuerpo del motor no cambia) | Sección 8 |
| Candados de arquitectura | `tests/test_arq_precio_m.py`, `tests/test_architecture.py` | Métodos de `ClienteMeli`; importadores de `write_client`; techos de tamaño de `app/etiquetas.py` (1115/1115) y `app/config_write.py` (948/948). Se actualizan a propósito, con su razón |
| Pantallas | `app/templates/`, `api_promos.py`, `.cursor/skills/verify-orbit/features/promociones.md` | Pantalla nueva |

## 5. Dos formas comparadas

**Forma A: dominio propio `app/promos/`.** Lee, guarda fotos diarias, evalúa y muestra. El motor de precios se entera de las promociones por **sus propias** fuentes (catálogo y Listings), sin depender del módulo. En la v2 escribe por puertas selladas.

> **Corrección (PROMOCIONES 02 B2):** en Mercado Libre el motor de precios sí lee `promo_observacion` de la última corrida `ok` del día, **solo para frenar** una publicación en promoción (`en_promocion`). No usa la vista `v_promo_vigente`, no evalúa ofertas ni escribe con el módulo: el dominio de promos sigue siendo el único dueño del descuento temporal. En Amazon el motor sigue con sus propias fuentes (Listings).

**Forma B: la promoción como un `precio_cambio` más del motor.** Una promoción sería una decisión con fecha de fin, con la compuerta, el candado y la reversa del motor.

| Criterio | A | B |
|---|---|---|
| Un dueño por dato | El precio de lista (`our_price`) es del motor y el descuento temporal (`discounted_price`) es de promos: sub-atributos distintos, cada uno con su propio `replace`/`merge` | Mezcla precio de lista y precio temporal. El cierre por observación deja de valer |
| Ciclo de vida externo | Invitación, fecha límite, co-financiamiento y salida se modelan como los da la plataforma | El motor no conoce invitaciones ni quién paga |
| Lo que el llamador debe saber | El motor solo sabe «hay precio de lista y precio de venta» | Todo el motor aprende de promociones |
| Dependencias | El bloque 0 protege aunque el módulo esté apagado | — |

**Elijo A.** Cada dato tiene un solo dueño. El motor aprende un único hecho de dominio que ya debía conocer (C2, C5).

## 6. Forma de los datos

### 6.1 Tipos de dominio (`app/promos/modelo.py`, puro)

```python
Plataforma = Literal["meli", "amazon_mx", "amazon_us"]
EstadoOferta = Literal["candidata", "pendiente", "activa", "terminada", "rechazada"]
QuienPaga = Literal["vendedor", "compartido", "plataforma", "desconocido"]

@dataclass(frozen=True)
class TipoPromo:            # registro: una fila por tipo, nada de if por tipo
    codigo: str
    plataforma: Plataforma
    paga_por_defecto: QuienPaga
    es_invitacion: bool              # PRICE_DISCOUNT = False: descuento propio siempre disponible
    etiqueta: str
    se_puede_aplicar: bool           # v2: MeLi sí; cupón u oferta de Amazon NO (no hay API)
    cargo: Literal["ninguno", "por_unidad", "por_campana"]

TIPOS: Mapping[tuple[Plataforma, str], TipoPromo]   # fuera del registro -> paga="desconocido", no se evalúa

@dataclass(frozen=True)
class OfertaPromo:          # una publicación frente a una promoción, en una lectura
    plataforma: Plataforma
    fuente: Literal["por_promocion", "por_publicacion", "amazon_promociones", "amazon_listings"]
    promo_ref: str           # "P-MLM18117190", "LGH-MLM1000", "PRICE_DISCOUNT" (sintético), promotionId
    clave_oferta: str        # ref_id del relámpago (igual en las dos lecturas: 29 de 29), inicio de la ventana
                             # de un descuento propio o de Amazon; "" si no hay más de una
    tipo: TipoPromo
    nombre: str | None
    inicio: datetime | None; fin: datetime | None; limite_aceptar: datetime | None
    externo: str; listing_id: int | None
    estado: EstadoOferta
    moneda: Moneda
    precio_lista: Decimal | None
    precio_promo: Decimal | None     # SOLO si está activa o pendiente
    rango: Rango | None
    descuento: Decimal | None
    cargo_promocion: Decimal | None
    financiamiento: Financiamiento   # paga, plataforma_pct, vendedor_pct
    stock_requerido: tuple[int, int] | None
    ref_plataforma: str | None
```

La unión entre lecturas se hace por `(plataforma, promo_ref, clave_oferta, externo)`. Si las dos lecturas no coinciden en el estado, gana `activa` o `pendiente`.

### 6.2 Evaluación (`app/promos/evaluacion.py`, pura)

```python
@dataclass(frozen=True)
class CuentaBase:           # de estimacion_reader.leer_cuentas_para_promos
    moneda: Moneda
    precio: Decimal          # el precio con el que se calculó la cuenta
    costo: Decimal; envio: Decimal; fee_fijo: Decimal
    proporcional: Decimal    # (fee_variable + isr + retencion_iva) / precio, sumados una sola vez
    observada_en: datetime   # observed_at del escenario

def leer_cuentas_para_promos(conn, listing_ids, *, as_of, max_edad=timedelta(hours=48)) -> Mapping[int, CuentaBase | SinCuenta]
def evaluar(oferta: OfertaPromo, base: CuentaBase | SinCuenta, precio: Decimal, umbral: Decimal) -> Evaluacion
```

**Lector propio en `estimacion_reader`, no `leer_cuenta`.** `leer_cuenta` invalida un escenario si la oferta tiene más de 6 h (`FRESHNESS_LIMIT`, `app/estimacion_insumos.py:41`) o si no es del día UTC. El catálogo de Mercado Libre corre una vez al día (11:30 UTC), así que la pantalla quedaría en `sin_datos` unas 19 horas al día.

El lector nuevo:
- Vive en el mismo archivo, así que `componentes` sigue con un solo dueño.
- Toma la última fila del escenario por publicación sin filtrar por S4 (en Amazon, una transición negativa escribe S3).
- Rechaza un estado distinto de `disponible` o una fila de más de 48 h, como `HORAS_MARGEN` de MELI ADS.
- Usa la columna `fee_variable`, que en Amazon ya incluye el multiplicador de IVA de 1.16 (`app/estimacion_siembra.py:521`). Las piezas de `componentes` no lo traen.

**Reglas.** El prototipo ejecuta las de la cuenta: quién paga (incluido `plataforma` = 100 %), precio de lista, pérdida de hoy, umbral de $299, desfase contra la lista, ganancia, reembolso y veredicto. La edad de 48 h y el desfase contra un precio promocional activo los cubre el lector y no se ejercitan con la foto de hoy, porque es del día y no hay promociones activas:
- Devuelve `sin_datos`, con su motivo, cuando:
  - no hay cuenta o la cuenta tiene más de 48 h;
  - falta el precio de lista o es 0 o menos;
  - hoy ya se pierde dinero;
  - quien paga es `desconocido`, o la promoción es `compartido` sin porcentaje;
  - en Mercado Libre, el precio queda debajo de $299 (ahí cambian el cargo fijo y el envío).
- Si quien paga es `plataforma` y no viene el porcentaje, se toma 100 %.
- **Desfase:** la cuenta vale si su precio coincide, con 1 % de tolerancia, con el precio de lista **o** con el precio promocional activo. Cuando corre una promoción, la siembra calcula la cuenta con el precio promocional. Con los dos precios en $299 o más en Mercado Libre, lo proporcional y lo fijo no cambian.
- Ganancia por pieza = `precio × (1 − proporcional) − costo − envío − fee_fijo − cargo_por_unidad`.
- Reembolso de una co-fondeada = `(lista − promo) × plataforma_pct`. Se evalúa con el **supuesto conservador** (el reembolso paga comisión e impuestos como el precio) hasta comprobarlo (sección 11). La pantalla dice que es un supuesto.
- Amazon: el cargo por canje de un cupón entra por pieza. El cargo por campaña de una oferta se muestra aparte.
- Venta extra necesaria = `ganancia_hoy / ganancia_promo − 1`.
  - Si la ganancia con promoción es 0 o menos: `pierdes_dinero`.
  - Si la venta extra no pasa del umbral (decisión 1): `te_cuesta_poco`. Si lo pasa: `te_cuesta_mucho`.
- La pantalla muestra siempre el número y aclara que la cuenta no incluye el gasto en anuncios ni las devoluciones.

### 6.3 Tablas (migración `0109_promociones01.sql` + reversa)

Siguen la Regla 4: montos `money_amount` con `moneda currency` y CHECK de pareja con la plataforma. Llevan cabecera `-- sonda-aplicada:`, reversa, `BEFORE TRUNCATE` y `GRANT`s explícitos: `app_ingest` escribe; `app_read` y `app_decide` leen.

```sql
CREATE TABLE promo_observacion (            -- solo se agrega (prohibir_mutacion + BEFORE TRUNCATE)
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ingest_run_id bigint NOT NULL REFERENCES ingest_run(id),
  platform platform NOT NULL,
  fuente text NOT NULL CHECK (fuente IN ('por_promocion','por_publicacion','amazon_promociones','amazon_listings')),
  promo_ref text NOT NULL, clave_oferta text NOT NULL DEFAULT '',
  tipo text NOT NULL, es_invitacion boolean NOT NULL, nombre text,
  inicio timestamptz, fin timestamptz, limite_aceptar timestamptz,
  externo text NOT NULL, listing_id bigint,
  estado text NOT NULL CHECK (estado IN ('candidata','pendiente','activa','terminada','rechazada')),
  moneda currency NOT NULL,
  precio_lista money_amount, precio_promo money_amount,
  precio_min money_amount, precio_max money_amount, precio_sugerido money_amount,
  descuento_pct numeric(7,4), descuento_monto money_amount, cargo_promocion money_amount,
  paga text NOT NULL CHECK (paga IN ('vendedor','compartido','plataforma','desconocido')),
  plataforma_pct numeric(7,4) CHECK (plataforma_pct BETWEEN 0 AND 100),
  vendedor_pct numeric(7,4) CHECK (vendedor_pct BETWEEN 0 AND 100),
  stock_min int, stock_max int, ref_plataforma text,
  crudo jsonb NOT NULL,                               -- sanear() + scrub() + sin bytes \x00
  observed_at timestamptz NOT NULL,
  CHECK (precio_promo IS NULL OR estado IN ('activa','pendiente')),
  UNIQUE (ingest_run_id, platform, fuente, promo_ref, clave_oferta, externo)
);
CREATE VIEW v_promo_vigente AS ...;  -- filas de la ÚLTIMA corrida ok=true por plataforma (filtro por ingest_run_id),
                                     -- sin ofertas con fin pasado; la edad sale de ingest_run
```

Son unas 270 filas por día en Mercado Libre: 99 por promoción y 173 por publicación (medido). Las fotos son la historia que AUTO-08 no tuvo.

### 6.4 Lectura de cada plataforma

**Mercado Libre** (`python -m app.promos ingest --platform meli`, diario a las 12:58 UTC: después de la estimación de las 12:45 y antes de la corrida de precios de las 13:10):
1. `GET /seller-promotions/users/{seller}?app_version=v2`, paginado.
2. `GET /seller-promotions/promotions/{id}/items?promotion_type=…`, sin filtro por estado (la ruta no recibe un parámetro de estado; cada oferta trae el suyo), paginado con `search_after`. Es la única lectura que ve publicaciones sin mapear en Orbit, y la que trae los porcentajes de las co-fondeadas [docs].
3. `GET /seller-promotions/items/{id}?app_version=v2` (lista), para cada publicación **activa** según la última observación `active` del catálogo. Hoy son 71. Es la única lectura que trae `PRICE_DISCOUNT`, y trajo 3 relámpagos que la 2 no trajo.

Reintentos y fallos:
- El adaptador usa `ClienteMeli(max_intentos=1)` y hace sus propios reintentos: 3, honrando `Retry-After` con `parse_retry_after_finito`.
- **Fatal para la corrida** (`ok=false`, no se guarda nada de ella): 401, 403, 429 o 5xx agotados en las lecturas 1 y 2, o un contrato roto.
- **Fallo aislado de una publicación** en la lectura 3 (404, o 400 por no elegible): va a `rows_skipped` con `skip_reason`.
- Pasa a fatal si fallan más de 5 seguidas o más del 20 %.

**Amazon** (`python -m app.promos ingest --platform amazon_mx|amazon_us`, diario):
1. `searchPromotions` en dos llamadas:
   - `PROCESSING,UPCOMING,RUNNING,CANCELLING` sin filtro de fecha.
   - `EXPIRED,CANCELLED,FAILED` con `updateDateAfter` igual a la última corrida ok (en la primera corrida, sin filtro).
2. `getPromotion` (`includedData=SELECTION`) y `getSelection`, para mapear a `listing`.
3. Los precios rebajados se proyectan desde `spapi_listing_estado_observation` (bloque 0), solo si su lectura tiene 36 h o menos. Si es más vieja, la corrida queda `ok=false` con motivo «Listings sin leer».
4. Va a 0.1 consultas por segundo con su propio `CuboTasa`. Los 5xx y timeouts se reintentan 3 veces en el adaptador, porque `SpapiClient.get` no los reintenta. Un 403 es fatal, con aviso «falta rol».

## 7. Bloque 0: el motor de precios aprende «precio de lista y precio de venta»

No depende del módulo de promociones ni de `v_promo_vigente`.

> **Corrección (PROMOCIONES 02 B2):** en Mercado Libre el motor de precios sí lee `promo_observacion` de la última corrida `ok` del día, solo para frenar (`en_promocion`); en Amazon sigue con sus propias fuentes (Listings). No usa la vista `v_promo_vigente`.

**Migración `0108_promociones01_lista.sql`** (Regla 4, `-- sonda-aplicada:` y reversa):

```sql
ALTER TABLE meli_publicacion_observation
  ADD COLUMN precio_original money_amount,
  ADD COLUMN precio_original_estado text
    CHECK (precio_original_estado IN ('ninguno','con_original','ilegible')),   -- NULL = fila anterior a 0108
  ADD CHECK (precio_original IS NULL OR (precio_original > 0 AND precio_original_estado = 'con_original'
                                        AND moneda IS NOT NULL));
  -- la moneda es la de `moneda`, la misma del item; un monto sin moneda no entra (Regla 4)

ALTER TABLE spapi_listing_estado_observation
  ADD COLUMN our_price money_amount, ADD COLUMN our_price_currency currency,
  ADD COLUMN descuentos jsonb,     -- ventanas normalizadas de discounted_price de la entrada ALL del mercado:
                                   -- [{start_at, end_at, value_with_tax, currency}]
  ADD COLUMN descuento_estado text
    CHECK (descuento_estado IN ('ninguno','solo_vencidos','vigente_o_futuro','ilegible')),  -- NULL = anterior a 0108
  ADD CHECK ((our_price IS NULL) = (our_price_currency IS NULL)),
  ADD CHECK (our_price IS NULL OR our_price > 0);
```

Si falla el parseo de `attributes`, **nunca** se omite la fila de estado: se marca `descuento_estado='ilegible'`. Así el SKU no sale de `_SQL_CANO`. La forma real se sondeó el 2026-12-04 sobre todas las publicaciones: 21 con descuentos vencidos y 1 con entrada B2B.

| Choque | Guarda | Dónde |
|---|---|---|
| C2, C3 | La observación del día que ya entrega `Vitrina` (la misma frescura con que hoy lee el precio observado) gana `en_promocion: bool`. Es verdadero si MeLi tiene `con_original`, o si Amazon tiene `vigente_o_futuro`, incluidas las ventanas programadas. También si alguna de las dos dice `ilegible`. `solo_vencidos` y `ninguno` dan falso | `app/meli/precio_mercado.py` y `app/spapi/precio_mercado.py` (`insumos`/`observado`) |
| C3 | En `_decidir_lectura`, **ya resueltos el canal y el modo del universo y antes de cotizar**: con `en_promocion`, la decisión sale `no_evaluado(en_promocion)`. El motivo va en `_MOTIVOS_PROPIOS_DEL_MOTOR` y en `app/etiquetas.py` (sube el techo de tamaño). `_SQL_MEDIR_PREVIA` lo excluye de la línea base. `_avisar_grupos_precio` lo excluye del aviso de «días sin evaluar» | `app/precio/corrida.py`, `tipos.py`, `compuerta_io.py`, `app/precio_avisos.py` |
| C4 | `Mercado.estado_vivo(unidad) -> EstadoVivo(precio, precio_lista, en_promocion)` reemplaza a `precio_vivo` en `_ejecutar_cas`. Se consulta **antes** de comparar con el precio esperado y antes del INSERT. Con `en_promocion` devuelve `saltado("en_promocion")`: no crea fila, no mueve el cortacircuito ni activa `freno_por_error`. MeLi hace 1 GET del item. Amazon lee Pricing más Listings con su propio `CuboTasa` de Listings. Si la lectura falla, cae en `sin_precio_vivo`, igual que hoy | `app/precio/cambios.py`, `puerto.py`, los dos `precio_mercado.py` |
| C5 huérfanas | `cerrar_huerfanas` usa `estado_vivo` y compara contra `lista_viva = precio_lista or precio` | `cambios.py` |
| C5 observación | `ObservacionPricing` gana `precio_lista: Importe \| None`. `cerrar_por_observacion` compara contra `lista_obs = precio_lista if precio_lista is not None else precio`, para los cierres `confirmado` y `sin_efecto`. **Nunca un O entre los dos**, que confirmaría cambios que no se aplicaron. En Amazon, `no_confirmado` exige una lectura de Listings dentro de `(despues_de, hasta]`; si no la hay, queda intacto hasta la siguiente | `tipos.py`, `cambios.py`, los dos `observado()` |

El bloque 0 no cambia el cuerpo de `construir_cuerpo_parche`: evita llegar a él cuando hay un descuento vigente o programado.

**Orden de despliegue:**
1. Migración 0108.
2. Catálogo de Mercado Libre y Listings de Amazon con el código nuevo (sus corridas de 11:30 y 05:05 UTC llenan las columnas).
3. Motor de precios.

Las filas anteriores a 0108 (estado `NULL`) no frenan nada, porque hoy no hay descuentos vigentes en ninguna plataforma (sección 2).

## 8. Escritura con aprobación (v2)

**Qué se puede aplicar desde Orbit:**
- Mercado Libre (PROMOCIONES 02, decisión 3: **solo `DEAL`**, el único tipo sellado por S5; el resto se abre uno por uno con su propia sonda):
  - Aceptar: `POST /seller-promotions/items/{id}?app_version=v2`, con el cuerpo de cada tipo en el registro.
  - Salir: `DELETE /seller-promotions/items/{id}`, con `promotion_type` y `promotion_id` en `params=` (la ruta sigue con `prohibir_query=True`). El tipo sale SIEMPRE de la observación, nunca del cuerpo HTTP.
  - Las rutas y los cuerpos se sellan en la sonda del bloque 5.
- Amazon, precio rebajado con fechas: bloque 7 (decisión 2: sí).
- **Amazon, cupones y ofertas: no hay API para crearlos.** Orbit los simula, David los crea en Seller Central y Orbit los lee.

**`promo_accion`** (migración 0110):
- **Columnas:** `accion IN ('aceptar','salir')`, la oferta (`platform`, `promo_ref`, `clave_oferta`, `externo`), `precio_pedido money_amount` + `precio_pedido_currency currency` (Regla 4: los dos nulos en `salir`, con CHECK de pareja), el modo y `actor` (0111; opcional, no vacío, inmutable y NULL en las filas anteriores).
- **Estados:** `pendiente → aceptada | rechazada | enviada_sin_acuse → observada_activa | observada_no_activa | terminada_sin_observar | superada`. Las transiciones las sella un trigger.
  - **Índices y cierre (precisión del plan de implementación, 2026-12-04):**
    - Índice 1: `UNIQUE (platform, promo_ref, clave_oferta, externo) WHERE estado = 'pendiente'`. Impide dos llamadas en vuelo sobre la misma oferta.
    - Índice 2: `UNIQUE (platform, promo_ref, clave_oferta, externo, accion) WHERE estado IN ('pendiente','aceptada','enviada_sin_acuse')`. Impide el doble «Aplicar» o el doble «Salir».
    - Una `pendiente` de **cualquier** acción (no solo `aceptar`) bloquea el siguiente clic de esa oferta mientras tenga menos de 5 minutos (`esperando confirmación`, 409); a los 5 minutos el siguiente clic la cierra `terminada_sin_observar` (huérfana). Es la única dueña de las `pendiente` de la oferta (`_prepara_oferta`, PROMOCIONES 02 A4).
    - «Salir» siempre puede insertarse sobre un `aceptar` en `aceptada` o `enviada_sin_acuse` (P2 #1 del relevo). Además, si la última `salir` de la oferta quedó `enviada_sin_acuse`, el nuevo «Salir» la marca `superada` (sin tocar `sellada_en`) antes de insertar: reintentar la reversa no tiene costo. Un `aceptar` `enviada_sin_acuse` **no** se reintenta solo y sigue bloqueando el «Aplicar» hasta la lectura.
    - Al sellar `aceptada` una acción, `app_admin` pasa a `superada` la acción contraria anterior de la misma oferta (P2 #2).
    - Solo la última acción efectiva se juzga contra la observación (P2 #3).
    - El detalle está en P6 de `docs/superpowers/plans/2026-12-04-promociones-01.md`.
  - **Huérfanas:** una fila `pendiente` con más de 5 minutos, porque el proceso murió entre el INSERT y el sello, también la cierra la lectura por observación (`pendiente → observada_* | terminada_sin_observar`). Así un reinicio a la mitad nunca deja una oferta atorada. Es el espejo de `cerrar_huerfanas`.
- **Roles:** `app_admin` inserta y sella el acuse; `app_ingest` cierra por observación, también las huérfanas.
- **Promoción corta:** un relámpago que empieza y termina entre dos lecturas, cuyo `fin` ya pasó al observar, cierra como `terminada_sin_observar`.

**Protocolo** (mismo orden inmutable que `precio_cambio`):
1. Clic de David.
2. INSERT `pendiente` + COMMIT.
3. Escritura por la puerta sellada.
4. Sello con el acuse.
5. Cierre por observación en la siguiente lectura.

| Respuesta | Qué pasa |
|---|---|
| 2xx | `aceptada` |
| 400 / 409 | `rechazada`, con el motivo |
| 401 / 403 | `rechazada`, sin reintento |
| 429 | Un reintento honrando `Retry-After` |
| 5xx o timeout | `enviada_sin_acuse`, sin reintento |

La tabla se aplica por el estado HTTP y el cuerpo sellado, aunque la respuesta venga vacía (Ola 4 #6: la matriz decía `enviada_sin_acuse` «sin cuerpo», pero el código sigue la tabla; una respuesta fuera de la tabla cae en `enviada_sin_acuse`). Si el rechazado es un **reintento de Salir** (el primero pudo llegar y solo se perdió la respuesta), la pantalla dice «puede que ya hayas salido; la lectura siguiente lo confirma».

**Modos** (escritos solo por `app/config_write.py`, con su candado transaccional; sube el techo de tamaño):
- **Aplicar** solo funciona en `live`; el precio pedido debe ser un descuento dentro del tope de 30 % sobre el precio de referencia (PROMOCIONES 02 A1).
- **Salir** (la reversa, Regla 7) funciona en `off` y en `live`, y su botón se ve en los dos, para `DEAL`. Al pasar de `live` a `off`, el cierre de huérfanas y el reintento tras `enviada_sin_acuse` siguen funcionando igual para «Salir».
- `MeliPromoWriteClient` recibe el permiso por operación: `aceptar` exige `live`; `salir` no.

**Bloque 7, Amazon** (decisión 2: sí):
- **El motor no cambia.** `construir_cuerpo_parche` queda igual: su `replace` no borra `discounted_price`. Está comprobado con ventanas vencidas (C1); el paso 3 de la sonda lo sella con una ventana futura.
- **Poner precio rebajado:** `op: "merge"` sobre `/attributes/purchasable_offer`, con los selectores (`marketplace_id`, `audience: "ALL"`, `currency`) y solo `discounted_price: [{"schedule": [{"start_at", "end_at", "value_with_tax": "<texto con 2 decimales>"}]}]`.
- **Salir (reversa, Regla 7):** el mismo `merge`, con `"discounted_price": null`.
- **Sin candado ni permisos nuevos.** No hay GET vivo, ni armador, ni candado `precio:<platform>`, ni `GRANT` sobre `ads_optimizer_lock`: los dos escritores tocan sub-atributos distintos. Solo viajan textos y `null`, así que `_exigir_cuerpo_serializable` (`app/spapi/write_client.py:72`) pasa sin más.
- **Una ventana a la vez.** El `merge` reemplaza el sub-atributo entero. Se rechaza «Aplicar» en cualquiera de estos casos:
  - la última lectura de Listings ya dice `vigente_o_futuro`;
  - hay una acción `aceptar` del mismo SKU en `pendiente`, `aceptada` o `enviada_sin_acuse` (cubre dos clics el mismo día con fechas distintas);
  - la lectura de Listings tiene más de 36 h.
  «Salir» siempre pasa.
- **«Salir» quita todas las ventanas del producto**, también las puestas en Seller Central. El botón lo dice: «Quitar el precio rebajado de este producto (también el que hayas puesto en Seller Central)».
- **`promo_accion`** guarda `ventana_inicio` y `ventana_fin`, que hacen falta para cerrar por observación y para `terminada_sin_observar`.
- **Aceptación de Amazon** = `_estado_aceptado` (`app/spapi/precio_write.py:178-190`): 2xx con `submissionId` y `status=ACCEPTED`. Un 200 con `INVALID` va a `rechazada`.
- **Sonda del bloque 7**, sobre 1 SKU de poca venta:
  1. `merge` con una ventana futura y GET: el precio de lista sigue igual y la ventana está.
  2. Con esa ventana puesta, el `replace` del motor con el mismo precio y GET: la ventana sigue. Sella C1 con una ventana futura, no solo con vencidas.
  3. `merge` con `null` y GET: sin descuento y el precio de lista sigue igual.

**Notas P2 de la v2** (del relevo; no bloquean y se resuelven en el plan del bloque 6):
1. Dejar pasar «Salir» con una acción `enviada_sin_acuse` o un `pendiente` huérfano: un DELETE sobre algo no aceptado falla sin daño. La otra opción es resolverlo con un GET puntual de la publicación.
2. Aceptar → salir → aceptar en el mismo día: la acción nueva debe ser la contraria de la última efectiva, y la fila superada se cierra al sellar.
3. Solo la última acción se juzga contra la observación; las anteriores cierran `terminada_sin_observar`.
4. Cerrar solo con observaciones posteriores al sello, con margen (espejo de `despues_de`, `app/precio/cambios.py:625`).
5. «No vista» no es «no activa» si la publicación se saltó en esa corrida. `pending` de Mercado Libre cuenta como aceptación lograda; se ve en «Corriendo ahora», con «Salir».
6. Tabla de respuestas total: un segundo 429, o un 404 u otro 4xx → `rechazada`; cualquier otra respuesta → `enviada_sin_acuse`.
7. El cierre compara también el precio observado con `precio_pedido`.
8. Los endpoints de escritura usan `exige_token` y `ConexionEscritura`, y el acuse guardado pasa por `scrub`.

## 9. Pantalla `promociones`

- **Selector de plataforma:** Mercado Libre, Amazon MX o Amazon US.
- **«Invitaciones abiertas»:** solo los tipos con `es_invitacion`, agrupados por promoción.
  - Nombre, quién paga («Tú pagas todo el descuento» o «Mercado Libre pone el 40 %») y fecha límite en hora de México.
  - Por producto: precio hoy, precio con la promoción (sugerido y mínimo), cuánto ganas por pieza hoy y con promoción, «necesitas vender X % más» y la etiqueta («Te cuesta poco», «Te cuesta mucho», «Pierdes dinero» o «Sin datos», este con el porqué).
- **«Corriendo ahora»:** lo activo, incluido el descuento propio y el precio rebajado de Amazon, con su fecha de fin.
- **Simulador:** eliges un producto y un porcentaje (o un cupón con su cargo) y ves la misma cuenta. Ahí vive el descuento propio. No guarda nada.
- **Pie:** «Leído hace X horas», tomado de `ingest_run`. Si pasan más de 36 h, aparece un aviso arriba.
- **v2:** «Aplicar» solo en `live`; «Salir» siempre.
  - En Mercado Libre, «Aplicar» usa el precio elegido dentro del rango de la invitación (sugerido, mínimo u otro).
  - En Amazon (bloque 7), «Aplicar» abre un formulario con precio rebajado, inicio y fin. La cuenta es la misma del simulador y se guarda en `promo_accion`.
- **Textos:** cada uno se lee como usuario antes de aprobar, sin jerga. La ficha va a `.cursor/skills/verify-orbit/features/promociones.md`.
- **Sin avisos por Telegram** (decisión 3): las invitaciones solo se ven en la pantalla.

## 10. Matriz de fallos

| Frontera | Nivel y por qué | Timeout / 429 / 5xx | 401 / 403 | Vacía o rota | Pieza vecina apagada | Modo, cierre de día, reinicio | Prueba (función de entrada real) |
|---|---|---|---|---|---|---|---|
| MeLi lecturas 1 y 2 | Promoción y día | 3 intentos con `Retry-After`; si se agotan, `ok=false` sin filas | Fatal, `ok=false`; **nada se marca terminado** | 0 promociones con `paging.total=0` es válido; sin `paging` → fatal | — | Una corrida abierta no es ok; UNIQUE por corrida | `ingesta_promos(conn, "meli")` con transporte falso |
| MeLi lectura 3 | Publicación y día | Igual, por publicación | Fatal | Lista vacía = sin promociones; un objeto → fatal | Inactiva → fuera del universo; 404 aislado → `rows_skipped` | Igual | ídem |
| Amazon promociones | Mercado y día | 0.1/s; 429 → espera anunciada; 5xx o timeout → 3 intentos | 403 → fatal, aviso «falta rol» | 0 es válido | Listings de más de 36 h → `ok=false` | Igual | `ingesta_promos(conn, "amazon_mx")` |
| Vista vigente | Plataforma | — | — | La última ok con 0 filas limpia todo | Ingesta caída → aviso a las 36 h. **El motor no usa la vista**; el de MeLi lee `promo_observacion` (no la vista) solo para frenar (B2) | — | `test_v_promo_vigente_*` |
| Cuenta de margen | Publicación | — | — | Sin cuenta, más de 48 h o desfase contra lista y promo → `sin_datos` | Estimación sin correr → `sin_datos` por edad | — | `evaluar(...)` y `leer_cuentas_para_promos(...)` |
| Catálogo y Listings (0108) | Publicación y día | Como hoy | Como hoy | `attributes` ilegible → fila con `ilegible` (se frena) | — | Filas viejas (`NULL`) no frenan; orden de despliegue en sección 7 | `ingesta catalogo` y `listings` con transporte falso |
| Motor ↔ promoción | Publicación, al decidir y al escribir | `estado_vivo` falla → `sin_precio_vivo` (como hoy) | Igual | `ilegible` → en promoción | En Amazon no importa; en MeLi, sin corrida `ok` del día no frena por `promo_observacion` y `estado_vivo` frena en vivo (B2) | Decisión `no_evaluado`, sin cooldown, sin freno y fuera de la línea base | `correr(...)` con un catálogo donde la mitad está en promoción: 0 decisiones subir o bajar (todas `no_evaluado(en_promocion)`), compuerta sin `movimiento_masivo` y 0 filas nuevas en `precio_cambio`; `cerrar_por_observacion(...)` y `cerrar_huerfanas(...)` con promoción entre medio |
| v2 POST/DELETE MeLi | Oferta y acción | Tabla de la sección 8 | `rechazada` | Acuse sin cuerpo → `enviada_sin_acuse` | Lectura caída → espera; nunca cierra sin observar | INSERT + COMMIT antes de escribir; un `pendiente` de más de 5 min lo cierra la lectura (huérfana); «Salir» en `off` y de inmediato sobre `aceptada`; dos índices únicos | `aplicar_accion(conn, accion_id)` con transporte falso; `cerrar_acciones_por_observacion(conn, run_id)` con un `pendiente` huérfano |
| Bloque 7 `merge` Amazon | SKU y mercado | Como el motor (`write_client`); 5xx o timeout → `enviada_sin_acuse` | `rechazada` | 200 con `INVALID` → `rechazada` | Listings de más de 36 h → rechaza «Aplicar» y deja «Salir» | Rechaza el clic con ventana `vigente_o_futuro` o con un `aceptar` abierto del mismo SKU; el motor no se toca | `aplicar_accion(...)` con transporte falso; la sonda del bloque 7 hace la ida y vuelta |

## 11. Lo que no está comprobado

1. Si un PUT de precio sobre un item en promoción lo rechaza Mercado Libre o lo saca de la promoción. El bloque 0 evita llegar a ese caso.
2. El `merge` con `discounted_price` y con `null` contra Amazon en vivo. La semántica sale de la documentación oficial y de los dos casos propios de `replace` (sección 3, C1). La sella la sonda del bloque 7.
3. **La base del reembolso de una co-fondeada.** Cambia el veredicto: con 50 % de Mercado Libre, la venta extra va de 13.2 % a 7.5 %. Se confirma con el primer pedido co-fondeado en `ledger_event`.
4. Los porcentajes de las co-fondeadas en la lectura 2: hoy no hay ninguna.
5. Los cuerpos de aceptación de Mercado Libre por tipo, y sus dos rutas posibles.
6. El cargo de Amazon por cupón u oferta antes de crearlo.

## 12. Bloques

| Bloque | Qué | Escribe en plataformas |
|---|---|---|
| 0 | Migración 0108, catálogo y Listings, guardas del motor (sección 7) | No; frena escrituras |
| 1 | Modelo, migración 0109, ingesta MeLi y vista | No |
| 2 | Ingesta Amazon (3 rutas GET y proyección de Listings) | No |
| 3 | Lector de cuentas, evaluador, pantalla, simulador y ficha verify-orbit | No |
| 5 | Sonda de sellado MeLi: aceptar y salir de un DEAL en una publicación de poca venta, ida y vuelta | Sí: 1 publicación, con permiso del plan |
| 6 | `MeliPromoWriteClient`, migración 0110, modo y botones | Sí, con clic de David |
| 7 | Sonda del `merge` (poner y quitar) y escritura del precio rebajado de Amazon | Sí: 1 SKU en la sonda; después, con clic de David |

La v1 son los bloques 0 a 3 y no escribe nada en ninguna plataforma. La v2 son los bloques 5 a 7 (el 4, avisos, se quitó por la decisión 3).

## 13. Decisiones de David (tomadas el 2026-12-04)

1. **Umbral de «te cuesta poco»: 10 %.** Con 10 %, hoy saldrían «te cuesta poco» 62 de 70 invitaciones de DEAL al 5 % mínimo, y ninguna al precio sugerido. Es apetito de riesgo, no evidencia: AUTO-08 no vio aumento medible con descuentos de 10 a 19 %.
2. **v2 desde Orbit: sí.** Orbit acepta y sale de promociones de Mercado Libre con el clic de David (bloques 5 y 6), y pone y quita precios rebajados con fechas en Amazon (bloque 7). Los cupones y ofertas de Amazon se siguen creando en Seller Central, porque no hay API.
3. **Avisos por Telegram: no.** Se quitan el bloque 4 y la tabla `promo_aviso`.
4. **Cargo de cupón u oferta de Amazon para el simulador** (sin respuesta; queda el comportamiento propuesto): el primero que se cree queda leído por la API. Hasta entonces, el simulador pide el monto.

**Implementación: todavía no** (David, 2026-12-04). Este documento queda como plan aprobado. El plan de implementación por bloques se escribe cuando David lo pida.

## Revisión: dónde quedó cada hallazgo

| Ronda | # | Sev. | Hallazgo | Verificado | Dónde quedó |
|---|---|---|---|---|---|
| 1 | 1 | P1 | La guarda en `escribir` sella `error`, alimenta el cortacircuito y el freno | Sí (`cambios.py:230-233, 319-334, 424`) | C4; sección 7, `estado_vivo` antes del INSERT |
| 1 | 2 | P1 | No había fuentes de `original_price` ni `our_price` | Sí | Migración 0108 |
| 1 | 3 | P1 | Retener tarde dispara `movimiento_masivo`; el bloque 0 dependía de la vista | Sí (`corrida.py:679-702`) | `no_evaluado(en_promocion)` antes de cotizar; sin vista |
| 1 | 4 | P1 | `discounted_price` de Amazon no se ingestaba | Sí | 0108 + proyección `amazon_listings` |
| 1 | 5 | P1 | Tolerancia cero y vista sin vigencia | Sí | Sección 6.4, fallos aislados; vista por corrida y fin |
| 1 | 6 | P1 | IVA 1.16 de Amazon, base del reembolso, contratos de `sin_datos` | Sí (`estimacion_siembra.py:521`) | Sección 6.2; sección 11, punto 3 |
| 1 | 7 | P1 | Solo lectura por publicación; UNIQUE; paginación | Sí, y la sonda mostró 3 relámpagos extra | Sección 6.4, tres lecturas |
| 1 | 8 | P1 | Regla 4, TRUNCATE, GRANTs, avisos sin estado | Sí | Sección 6.3; `promo_aviso` (quitada después por la decisión 3) |
| 1 | 9 | P1 | `updateDateAfter`, 5xx de Amazon, `Retry-After`, modo, doble clic, carrera | Sí | Secciones 6.4, 8 y 10 |
| 1 | 10–11 | P2 | `get_lista`; números; horario; `sanear` | Sí | Secciones 2, 4, 6.3 y 6.4 |
| 2 | 1 | P1 | UNIQUE sin `fuente`; `ref_id` entre lecturas; `PRICE_DISCOUNT` como invitación | Sí; `ref_id` igual en 29 de 29 (sonda nueva) | `fuente` en UNIQUE; `es_invitacion` |
| 2 | 2 | P1 | `leer_cuenta` caduca a las 6 h; desfase con promo activa; `paga=plataforma` | Sí (`estimacion_insumos.py:41`, `estimacion_reader.py:124-136`) | `leer_cuentas_para_promos` (48 h); desfase contra lista o promo; plataforma = 100 % |
| 2 | 3 | P1 | Descuento programado; huérfanas por `precio_vivo`; el O en el cierre | Sí (`cambios.py:577`) | `vigente_o_futuro`; `estado_vivo` en huérfanas; `lista_obs` sin O; ventana de Listings en Amazon |
| 2 | 4 | P1 | Tabla mal nombrada; Regla 4; ventanas múltiples; `ilegible`; corte agnóstico; aserción | Sí (`spapi_listing_estado_observation`, 0035) | Migración 0108 en la sección 7; señal por `Vitrina`; aserción corregida |
| 2 | 5 | P1 | `app_admin` sin permiso de candado; orden y TTL; campos hermanos; corrida apagada | Sí (`0001_initial.sql:1503`) | Superado por el relevo: el bloque 7 ya no usa candado ni `GRANT` |
| 2 | 6 | P1 | Reversa en `off`; reversa de Amazon; ciclo de `promo_accion` | Sí | Sección 8, modos y `promo_accion` |
| 2 | 7 | P2 | Techos de tamaño; aviso de días sin evaluar; contratos de clientes | Sí (`test_architecture.py:112-125`) | Secciones 4 y 7 |
| 3 | 1 | P1 | Bloque 7: la copia viva trae `float` y `_exigir_cuerpo_serializable` la rechaza; `acota_espera_de_cerrojos` no hace nada con autocommit | Sí (`write_client.py:72-84`, `lock.py:124-133`) | Superado por el relevo: con `merge` no hay copia viva ni candado |
| 3 | 2 | P1 | `promo_accion`: un `pendiente` huérfano queda atorado; el índice único bloquea «Salir» tras `aceptada`; falta la moneda del precio pedido | Sí (sin cierre de huérfanas en el diseño) | Sección 8: cierre de huérfanas a los 5 min, dos índices parciales, par aceptar-salir y `precio_pedido_currency` |
| Relevo | 1 | P1 | Bloque 7: la premisa «`replace` borra lo omitido» es falsa; la reversa diseñada no quitaba el descuento; el candado y el `GRANT` sobraban | Sí: LQ-FV4D-DY2I y QM-UZYQ-YFA8 con `aplicado=true` conservan su `discounted_price` | C1 y C6 reescritos; bloque 7 con `merge` y `null`, sin GET vivo, candado ni `GRANT` |
| Relevo | P2 1–8 | P2 | Detalles de `promo_accion` y de la tabla de respuestas | — | «Notas P2 de la v2» en la sección 8 |
| Relevo | 2 | — | APROBADO sin P0/P1; 5 notas: dos clics el mismo día, paso 3 de la sonda, Listings de más de 36 h, «Salir» quita todas las ventanas, captura en la pantalla | — | Bloque 7 en la sección 8, fila de la sección 10 y sección 9 |
