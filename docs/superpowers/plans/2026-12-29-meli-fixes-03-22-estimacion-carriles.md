# MELI FIXES 03, bloque 2.2: un carril por plataforma y `procesar_publicacion()` tipado en la estimación

Plan sin código. El código va en otro PR. Base medida: `master` en `3fd7b54b8e06235bdbb9fcc3bf0e306a9aa3496d` (trae la Etapa 1, PR A: 1.2, 1.5 estimación y 1.6a).

- **Qué es:** un refactor de `app/estimacion_ingest.py`. Conserva la conducta.
- **Qué no cambia:** filas escritas, `source_event_id`, `canonical_input`, motivos, sello de `ingest_run`, mensajes y código de salida de `main`, orden de transacciones, SQL, llamadas HTTP, firmas que usan las pruebas.
- **Sin migraciones, sin escrituras a plataformas.** La ingesta solo consulta comisiones.
- **Orden:** el PR de código sale de `master` **solo después** de que la Etapa 1 esté desplegada y comprobada.

## 1. Estado actual verificado en `3fd7b54b`

### 1.1 `ejecutar_ingesta` y las cinco funciones con ramas por plataforma

`ejecutar_ingesta` ocupa las líneas 381-605 de `app/estimacion_ingest.py` (el comentario de su `noqa: PLR0915` empieza en 376). El módulo tiene 739 líneas.

| Función | Líneas | Ramas por plataforma |
|---|---|---|
| `_persistir_fee_item` | 219-257 | `if oferta.platform == "meli"` (230): elige canónica y `source_event_id` |
| `_resolver_oferta_item` | 347-358 | `if platform == "meli"` (349) |
| `_huella_item` | 361-365 | `if platform == "meli"` (363) |
| `_cotizar_item` | 368-373 | `if es_meli` (370) |
| `ejecutar_ingesta` | 381-605 | publicaciones sin cliente MeLi (419, 424, 425), `es_meli` (438, 439), `- {"meli"}` (599) |

La bandera: `espera_agotada = getattr(meli_client, "espera_agotada", False)` (565). `ClienteMeli` la declara siempre (`app/meli/client.py:147`); el `getattr` cubre `None` y el doble `object()` de `tests/test_precio02_escenario_meli.py:1224` y `:1231`.

### 1.2 Orden de transacciones y puntos de commit o rollback

La conexión no es `autocommit`. Cada `with conn.transaction()` de primer nivel confirma al salir bien y revierte si el bloque levanta.

| # | Líneas | Qué hace | Si falla |
|---|---|---|---|
| — | 404 | lee el snapshot SQLite del bridge | `InsumosError`, no hay corrida |
| T1 | 408-413 | `SELECT` de `listing` | levanta, no hay corrida |
| — | 418-425 | sin cliente MeLi: aparta sus publicaciones y las cuenta | sin E/S |
| T2 | 427-428 | `abrir_run` | levanta, no hay corrida |
| — | 439-453 | primera publicación Amazon: `ProductFeesClient()` | sella `ok=false` (444-452) y relanza |
| T3 | 461-464 | resolver oferta | rollback, `oferta_excepcion`, siguiente |
| T4 | 472-475 | sin oferta: huella | rollback, `oferta_excepcion`, siguiente |
| T5 | 481-490 | escenario negativo (su `with` interno, 300, es SAVEPOINT) | rollback, `escenario_persistencia`, siguiente; el motivo de la oferta no se cuenta |
| T6 | 209-212 | guardar oferta | rollback, `oferta_persistencia`, siguiente |
| — | 511-523 | `intentadas` y cotización HTTP, **sin transacción** | `fee_excepcion`, siguiente |
| T7 | 230-254 | canónica (fuera de la transacción) y guardar comisión | rollback, `fee_persistencia`, siguiente |
| T8 | 272-281 | sembrar y guardar escenario | rollback, `escenario_persistencia` |
| — | 559-561 | `finally`: cierra el cliente de comisiones propio | — |
| T9 | 575-583 | sellar la corrida | levanta; la corrida queda abierta |

Los criterios de `ok` de 1.5 (565-574): `ok = not (sin_cotizar or espera_agotada or fallas or sin_escenarios)`, con `fallas` = suma de `_SKIPS_FALLA` y `sin_escenarios` = había publicaciones (antes de apartar las de MeLi) y ninguno nuevo ni reutilizado.

La regla 1.6a (SKU cambiado) **no vive en este módulo**: `estimacion_reader.ultimo_contexto` (796) toma `seller_sku` y `asin` de la fila `listing` de hoy y la negativa se guarda por `sembrar_escenario_negativo_transicion`. El refactor no toca ninguna de las dos y conserva la llamada.

### 1.3 Regla 2: el mismo patrón en `app/estimacion_*.py`

```
rg -n 'getattr|hasattr|platform\s*(==|!=|in|not in)|["'"'"']meli["'"'"']|es_meli' app/estimacion_*.py
```

| Hallazgo | Qué es | Decisión |
|---|---|---|
| `estimacion_ingest.py`: las filas de 1.1 y el `getattr` de 565 | el defecto del bloque | **entra** |
| `estimacion_ingest.py:630-633` `_NOMBRE_PLATAFORMA` | tabla de nombres para el aviso | se queda: es dato |
| `estimacion_siembra.py:350` | `partir_fees_meli` o `partir_fees` | fuera (P2, sección 5) |
| `estimacion_siembra.py:737` | un solo despacho a `_sembrar_meli`, que ya es su carril | fuera (P2) |
| `estimacion_reader.py:588, 593` | `_cambio_de_producto`: identidad por variantes en MeLi | fuera (P2) |
| `estimacion_reader.py:688` | filtro SQL `platform = 'meli'` de un lector de MeLi | fuera: no es una rama |
| `estimacion_universo.py`, `estimacion_fees.py`, `estimacion_insumos.py` | registros por plataforma (diccionarios y tuplas) | fuera: son dato |

`getattr` y `hasattr`: una sola aparición, la 565.

## 2. Diseño (`architect`)

### 2.1 Piezas que toca

`ejecutar_ingesta` la llaman `main` (CLI `ingest estimacion`, que corre `tools/refresh_estimacion.sh` cada 6 h) y las pruebas. Las pruebas parchean en `app.estimacion_ingest`: `resolver_oferta_para_listing`, `resolver_oferta_meli`, `cotizar_oferta`, `ProductFeesClient`, `persistir_escenario`, `sembrar_escenario_desde_refs` y `MeliCredentials`; e importan `_persistir_escenario_item` y `_persistir_fee_item`. Esos nombres y firmas se conservan.

### 2.2 Tres formas comparadas

| Forma | Cómo se ve | A favor | En contra |
|---|---|---|---|
| **A. Un objeto por carril, resultado plano (elegida)** | `_CarrilAmazon` y `_CarrilMeli` con los mismos métodos; `procesar_publicacion()` no sabe la plataforma | cada estado tiene un dueño (cliente de comisiones en Amazon, cliente y cotizador en MeLi); se pregunta la plataforma una sola vez | dos clases y un `Protocol` nuevos |
| B. Un registro de funciones | `Carril(resolver=..., huella=..., cotizar=..., evento=...)` armado por fábricas | menos clases | el estado queda repartido en clausuras; `preparar`, `cerrar` y la omisión sin cliente necesitan más callables; difícil de seguir |
| C. Un lazo por plataforma | `_ingestar_amazon()` e `_ingestar_meli()` completos | cero ramas | duplica persistencia y conteo, y cambia el orden de escritura (hoy es por `listing.id`, intercalado). Rompe la conducta |

Variante de A descartada: poner los carriles en un módulo nuevo. Los parches de las pruebas sobre `app.estimacion_ingest` dejarían de surtir efecto. El módulo tiene 739 líneas contra un techo de 900; se esperan unas 800 a 850. No se sube ningún techo ni se agrega entrada a `ALLOWLIST_TAMANO`.

Para el resultado se descartó una unión de variantes (`SinOferta | Cotizada | ...`): una publicación avanza por etapas y puede dejar dos saltos (comisión con error y luego escenario que no se guarda), así que las variantes se multiplican.

### 2.3 Tipos y firmas

```python
class Publicacion(NamedTuple):
    listing_id: int
    platform: str
    external_id: str
    seller_sku: str | None


@dataclass(frozen=True)
class ResultadoPublicacion:
    platform: str
    skips: tuple[str, ...] = ()
    intentada: bool = False                     # llegó a cotizarse (o se omitió el carril)
    oferta_reutilizada: bool | None = None      # None: no se guardó oferta
    fee_reutilizado: bool | None = None         # None: no se guardó comisión
    fee_con_error: bool = False                 # cotizada = fee guardado y sin error
    escenario_reutilizado: bool | None = None   # positivo o negativo
    espera_agotada: bool = False


class _Carril(Protocol):
    motivo_omision: str | None                  # solo MeLi sin cliente
    lee_bridge: bool                            # para `sin_oferta_fresca`
    def preparar(self) -> None: ...             # Amazon crea `ProductFeesClient` una vez
    def resolver_oferta(self, conn, pub, ahora) -> ResultadoResolucionOferta: ...
    def huella(self, conn, pub, motivo) -> str: ...
    def cotizar(self, oferta, reloj_fee) -> ResultadoCotizacion: ...
    def espera_agotada(self) -> bool: ...       # Amazon: False
    @staticmethod
    def evento_fee(oferta, cotizacion, attempted_at) -> tuple[dict, str]: ...


_TIPO_CARRIL = {"amazon_mx": _CarrilAmazon, "amazon_us": _CarrilAmazon, "meli": _CarrilMeli}


def procesar_publicacion(
    conn, carril: _Carril, pub: Publicacion, *, ahora, reloj_fee, run_id
) -> ResultadoPublicacion: ...
```

`_TIPO_CARRIL` es el único lugar que asocia plataforma y carril. Una plataforma fuera de la tabla falla ruidosa (hoy caería en Amazon); un candado exige que sus llaves sean `plataformas_con_cotizador()`. `_persistir_fee_item` conserva su firma y usa `_TIPO_CARRIL[oferta.platform].evento_fee(...)` dentro de su `try`. Solo `_CarrilAmazon` tiene `cerrar()`.

### 2.4 Cuerpo de `procesar_publicacion` y del lazo

`procesar_publicacion` mantiene las etapas T3 a T8 de 1.2 en el mismo orden, con el `try` por fuera de cada `with`:

1. T3 `carril.resolver_oferta`. Excepción: `oferta_excepcion`.
2. Sin oferta (ayudante `_sin_oferta`): T4 `carril.huella`, T5 negativa. `escenario_reutilizado` se anota **dentro** del `with` de T5, como hoy se cuenta antes del commit. Si T5 levanta: `escenario_persistencia`; si no, el motivo de la oferta.
3. T6 `_persistir_oferta_item`; después `intentada=True`.
4. `carril.cotizar`, sin transacción. Haya excepción o no, a continuación `espera_agotada = carril.espera_agotada()`.
5. T7 `_persistir_fee_item`; con `estado == "error"` suma `error_code or "fee_error"`.
6. T8 `_persistir_escenario_item`.

El lazo solo prepara, procesa y suma:

```python
for pub, carril in pendientes:
    try:
        carril.preparar()
    except Exception:
        ...  # T9 con ok=False y los conteos acumulados, y relanza (igual que hoy)
    tally.sumar(procesar_publicacion(conn, carril, pub, ...))
```

Antes de `abrir_run`, las publicaciones de un carril con `motivo_omision` se apartan y se suman de una vez como `ResultadoPublicacion(platform, skips=(motivo,), intentada=True)`. Se hace antes del lazo, no dentro, para que un fallo al crear el cliente de Amazon selle los mismos conteos que hoy. Después del lazo, T9 y los criterios de `ok` quedan igual; `sin_oferta_fresca` usa las plataformas de `pendientes` con `lee_bridge`.

**El `getattr` desaparece** porque la bandera sale de cada cotización en vez de leerse al final. La espera solo puede agotarse dentro de `cotizar` (es la única llamada de la ingesta al cliente MeLi) y no se desmarca. El doble `object()` de las pruebas nunca llega a cotizar, así que esas pruebas no cambian.

Se borran `_resolver_oferta_item`, `_huella_item`, `_cotizar_item`, `_contar_transicion_negativa_huella`, `_Tally.negativos` y el `noqa: PLR0915`. `_huella_meli_actual` pasa a ser el método `huella` de MeLi.

## 3. Matriz de fallos

La entrada real del flujo es `ejecutar_ingesta` (o `main`). Las pruebas marcadas † entran por una pieza y solo complementan. Las «U0-x» son las nuevas de la sección 4. «Hoy» significa que la conducta es la de la base y se conserva.

| Frontera | 1. Nivel y por qué | 2. Timeout, 429/500, 401/403, vacío o incompleto | 3. Pieza vecina apagada o lectura fallida | 4. Modo, cierre de día, reinicio | 5. Prueba |
|---|---|---|---|---|---|
| Snapshot SQLite del bridge | Corrida: un archivo para todo Amazon | Ilegible: `InsumosError`, `main` sale 1, sin corrida. Vacío: Amazon sin oferta, `sin_oferta_fresca`, sale 1 | Bridge sin refrescar: `sin_oferta_fresca`, sale 1. MeLi no lo usa | Se relee entero en cada corrida | U0-e (snapshot vacío e ilegible, por `main`) |
| Lectura de `listing` (T1) y `abrir_run` (T2) | Corrida | Error de Postgres: levanta, sale 1, sin fila en `ingest_run`; `cron-avisa` avisa por el código | Sin publicaciones: `ok=true`, nada escrito | Reinicio: nada que limpiar | U0-d (`abrir_run` levanta: no queda fila) |
| Credenciales y `ClienteMeli` (`main`) | Corrida y carril MeLi | Sin credenciales: carril omitido, `meli_sin_cliente`, `ok=false`; Amazon sigue | No bloquea a Amazon | Cada corrida reintenta | `test_ingesta_meli_sin_cliente_salta_meli_y_sigue`; `test_ingesta_meli_sin_cliente_llega_a_amazon` |
| `ProductFeesClient()` | Corrida: sin secretos no hay Amazon | Levanta: sella `ok=false` y relanza | Solo MeLi: no se construye | La siguiente corrida reintenta | `test_ctor_amazon_falla_sella_run_sin_huerfano`; `test_ingesta_meli_no_toca_secretos_amazon`; U0-a |
| Resolver oferta y huella (T3, T4) | Publicación: fallo aislado | Excepción: `oferta_excepcion`, `ok=false`. Sin oferta: motivo, normal | Lectura de catálogo MeLi vieja o ausente: negativa | Cambio de día: frescura de 6 h contra `ahora`. Reinicio: huella estable, reutiliza | `test_ejecutar_ingesta_skip_reason_cerrado`; `test_negativa_meli_reutiliza_en_segunda_corrida` |
| Guardar negativa (T5) | Publicación | Excepción o motivo desconocido: `escenario_persistencia`, `ok=false`. Sin contexto previo: nada | SKU cambiado: usa el SKU de hoy (1.6a) | Reinicio: `source_event_id` evita duplicados | `test_sku_nuevo_con_oferta_vieja_guarda_la_negativa_e_invalida`; `test_motivo_de_oferta_desconocido_se_cuenta_y_no_escribe`; U0-c |
| Guardar oferta (T6) | Publicación | Excepción: `oferta_persistencia`, sin cotizar, `ok=false` | — | Reinicio: idempotente | `test_ejecutar_ingesta_idempotente_segunda_corrida`; U0-b |
| Product Fees de Amazon (HTTP) | Publicación; «cero cotizadas» por plataforma | Error guardado como observación; escenario con motivo `fee_no_disponible` que no borra el margen anterior; rechazo del producto sí invalida. Plataforma entera sin cotizar: `ok=false`. Excepción: `fee_excepcion` | No depende de MeLi | Cada corrida reintenta | `test_403_persiste_error_sin_retry` †; `test_429_agotado_persiste_error` †; `test_fallo_pasajero_al_cotizar_conserva_el_margen`; `test_arreglos03_dj_cotizaciones_todas_fallidas_sellan_ok_falso`; `test_ejecutar_ingesta_http_sin_txn` |
| `listing_prices` de MeLi (HTTP) | Publicación; la espera es de la corrida (el presupuesto es del cliente) | Igual que arriba (`fee_error` o `fee_contrato_incompatible`). Espera agotada: el resto queda sin cotizar, `meli_espera_agotada`, `ok=false` | Amazon sigue | Presupuesto nuevo en cada corrida | `test_estimacion_espera_agotada_no_golpea_mas_y_amazon_sigue`; `test_carril_meli_persiste_y_sella_run` |
| Guardar comisión (T7) | Publicación | Excepción o resultado incompleto: `fee_persistencia`, `ok=false` | — | Reinicio: idempotente por evento | `test_fee_malformado_se_cuenta_no_tumba` †; `test_persistir_fee_idempotente_por_outcome` †; U0-b |
| Guardar escenario (T8) | Publicación | Excepción: `escenario_persistencia`, `ok=false` | Costo, FX, envío o política ausentes: escenario `incompleta` con motivo | Valoración = día UTC de la comisión | `test_corrida_con_salto_de_persistencia_no_queda_ok`; `test_escenario_conserva_fecha_economica_si_fee_cruza_medianoche` †; U0-b |
| Sello y salida (T9, `main`) | Corrida: es lo que `cron-avisa` mira | Falla el sello: levanta, sale 1, corrida abierta | 0 escenarios con publicaciones: `ok=false` | Reinicio a la mitad: cada publicación ya confirmó; la corrida abierta la ve `salud`; la siguiente rehace. No hay modos ni interruptores en este flujo | U0-d (falla el sello: la corrida queda abierta); `test_carril_meli_persiste_y_sella_run`; `test_corrida_sin_ningun_escenario_no_queda_ok_y_avisa`; `test_oferta_ausente_junto_a_una_buena_sigue_ok` |

Los consumidores de `estimacion_escenario` (`/precios`, anuncios, promociones) no se tocan: reciben las mismas filas.

## 4. PR de código

Un solo PR, sin migraciones, en `app/estimacion_ingest.py` y `tests/test_estimacion_carriles.py`. Ninguna prueba existente se edita.

| Unidad | Qué hace | Rojo antes → verde después |
|---|---|---|
| U0 | Caracterización por `ejecutar_ingesta`: (a) falla el cliente de Amazon con publicaciones MeLi sin cliente antes y después por `id`, y el sello cuenta todas; (b) comisión con error y escenario que no se guarda dejan dos saltos, y falla al guardar la oferta o la comisión; (c) sin oferta y sin contexto previo solo suma el motivo; (d) `abrir_run` o el sello levantan; (e) snapshot vacío e ilegible por `main` | **Verde en la base** y sigue verde. No demuestra el cambio; demuestra que no cambió la conducta |
| U1 | `ResultadoPublicacion`, `procesar_publicacion()` y `_Tally.sumar` | suite intacta |
| U2 | Carriles, `_TIPO_CARRIL`, borrar los ayudantes y el `noqa` | candado: rojo en la base → verde |

**Candado estructural** (AST sobre `app/estimacion_ingest.py`, en el archivo de pruebas nuevo):

1. no hay llamadas a `getattr`;
2. la constante `"meli"` solo aparece como llave de `_TIPO_CARRIL` y de `_NOMBRE_PLATAFORMA`, y no existe el nombre `es_meli`;
3. `set(_TIPO_CARRIL) == set(plataformas_con_cotizador())`.

En la base falla por las líneas 230, 349, 363, 370, 419, 424, 425, 438, 565 y 599 y porque `_TIPO_CARRIL` no existe. El candado entra en el commit de U2 y la salida roja se obtiene corriéndolo contra la base; el PR pega las dos salidas.

**Comandos** (laboratorio; comisiones siempre con `httpx.MockTransport`):

```bash
export ORBIT_TEST_DSN=postgresql://orbit@127.0.0.1:55449/postgres
python -m pytest tests/test_estimacion_carriles.py tests/test_estimacion_fees.py \
  tests/test_estimacion_meli_commit.py tests/test_estimacion_venta.py \
  tests/test_precio02_escenario_meli.py tests/test_meli_fixes02_vigencia.py \
  tests/test_meli_fixes03_a.py tests/test_meli_fixes_02_c.py \
  tests/test_precio02_contratos.py tests/test_architecture.py -q
ruff check app/estimacion_ingest.py tests/test_estimacion_carriles.py
```

Medido en `3fd7b54b`, sin el archivo nuevo: **348 passed, 2 skipped** en 3 min 42 s. CI completo en verde antes del merge. Si cambiaron líneas en `master`, se vuelven a medir al empezar.

### 4.1 Paridad entrada → salida

Volcado desechable en `.tmp-ao/`, corrido en la base y en la punta del PR sobre una base de laboratorio recién creada cada vez, con `now_utc` y `fee_now_utc` fijos.

| Carril | Casos |
|---|---|
| Amazon MX (`fba` y `fbm`) y Amazon US (`fbm`) | éxito; segunda corrida; 429; 403; `InvalidParameterValue`; timeout; oferta vieja con y sin contexto previo; SKU cambiado |
| Mercado Libre | éxito; segunda corrida; 429 con espera agotada; 403; cuerpo incompleto; publicación pausada; variantes sin mapear; sin cliente; SKU cambiado |
| Mezclados | `id` intercalados; falla cada uno de T6, T7 y T8; falla el cliente de Amazon |

De cada caso se vuelca: `ResultadoIngestaEstimacion`, la fila de `ingest_run`, todas las columnas de `estimacion_oferta_observation`, `estimacion_fee_observation` y `estimacion_escenario` salvo las horas que ponga la base, y la **traza ordenada** de la conexión (entrada y salida de cada transacción, primeros 60 caracteres de cada SQL y cada llamada HTTP simulada). El `diff` debe salir vacío y se pega en el PR.

### 4.2 Despliegue y comprobación

1. Requisito: Etapa 1 desplegada y comprobada. No desplegar ni reiniciar `orbit-app-1` entre las 00:00 y las 01:20 UTC del 2026-12-30.
2. Antes, solo lectura: última corrida `bridge_estimacion_fees` (`ok`, filas, `skip_reason`) y conteo de márgenes por plataforma y situación.
3. `tools/despliegue/desplegar.sh --ensayo`, `desplegar.sh` y `checklist.sh` según `docs/DEPLOY.md`, por `ssh goncloud`.
4. Después: `/health` 200; la siguiente corrida real de `refresh_estimacion.sh` con `ok`, conteos y `skip_reason` comparables con la anterior, explicando cada diferencia; el mismo conteo de márgenes; `/precios` igual.
5. Sin caso vivo, salvo que ocurra solo: espera agotada, sin cliente MeLi, fallo al crear el cliente de Amazon y fallos de persistencia. El cierre lo dice así.

Reversa: `tools/despliegue/rollback.sh`; no hay migración ni datos nuevos.

## 5. Notas P2 y residuales (regla 4)

Van al issue de seguimiento y al `PENDIENTE` del cierre.

1. **Ramas por plataforma fuera de la ingesta:** `estimacion_siembra.py:350` y `:737`, `estimacion_reader.py:588` y `:593`. No son parte de las cinco funciones; moverlas tocaría la siembra y la vigencia del margen.
2. **401/403 no detiene la corrida** (existe en la base): se guarda como `fee_no_disponible` sin borrar márgenes y las demás publicaciones siguen. Si otras de la plataforma cotizan, la corrida queda `ok=true`.
3. **Única diferencia de conducta del diseño:** un cliente MeLi que llegara ya agotado y sin ninguna publicación que cotice no marcaría `meli_espera_agotada`. `main` crea un cliente nuevo en cada corrida, así que no ocurre en operación.
4. **Commit de la negativa fallido** (existe en la base): cuenta el escenario y además `escenario_persistencia`. Se conserva.
5. **Fallo en T1 o T2** (existe en la base): no queda fila en `ingest_run`; avisa el código de salida.

## 6. Veredicto de revisión independiente (Opus)

**APROBADO en ronda 1, sin P0/P1 ni cambios requeridos.**

- Revisor: Opus. Corrida `dd11ff7f-119a-4c9f-a6bd-8ac4b4e7694b`.
- Commit revisado: `fe0ed66dbcc813b3d12d83338d16bfbdc0cfbd47`.

**Nota operativa.** Al revisor se le denegó el permiso de `gh api` y `ao review submit` en Windows. El veredicto se tomó textual de su salida y lo registra aquí el autor del plan por encargo del coordinador.

**Notas opcionales de Opus** (no bloquean):

1. En el PR de código, Amazon México y Amazon Estados Unidos comparten la misma instancia de `_CarrilAmazon`: un solo cliente de comisiones por corrida.
2. Anotar en el issue de seguimiento del encargo que un 401/403 en la estimación hoy no detiene la corrida. Es conducta preexistente que el refactor conserva (sección 5, nota 2).
