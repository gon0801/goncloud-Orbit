# MELI FIXES 03, bloque 2.3: una sola interpretación de la respuesta al escribir promociones

Plan sin código. El código va en otro PR. Base medida: `master` en `39fff0d0`.

- **Camino de dinero.** Aceptar y salir de una promoción en Mercado Libre; poner y quitar el precio rebajado en Amazon.
- **Qué no cambia:** estados, códigos, motivos y acuse guardado; cuerpos y URLs enviados; reintentos; permisos por modo. Única diferencia visible: el texto de un 409 de Amazon (sección 2.3).
- **Sin escrituras reales.** `promos_escritura` está en `live` en producción. Todo se prueba con red simulada (`httpx.MockTransport`) y Postgres de laboratorio.
- **Orden:** el PR de código sale de `master` **después** de que la Etapa 1 esté desplegada y comprobada, y se despliega separado de 2.4.

## 1. Estado actual verificado en `39fff0d0`

### 1.1 La respuesta se interpreta dos veces

| Pieza | Mercado Libre, `app/meli/promo_write_client.py` | Amazon, `app/promos/amazon_escritura.py` |
|---|---|---|
| Tipo de acuse | `AcusePromo`, líneas 77-85 | `AcuseAmazon`, líneas 105-113 (mismos 5 campos) |
| Saneado | `_saneado`, 131-147; `_cuerpo_respuesta`, 150-160 | `_saneado`, 275-289; `_cuerpo_respuesta`, 292-300 (misma conducta) |
| Sin respuesta (timeout, red) | `_enviar`, 266-283 | `ejecutar_merge`, 319-336 |
| Clasificación HTTP | `_acuse`, 290-349 | `ejecutar_merge`, 337-395 |
| Reintentos | 429 una vez, `_enviar` 284-287 | 401 y 429 una vez, dentro de `SpapiWriteClient.patch_listing` |

`app/promos/libro.py:173-183` declara además un `Protocol` `Acuse` para aceptar los dos tipos, y `acciones.py:262` usa la unión `AcusePromo | AcuseAmazon`.

La tabla estado HTTP → estado de la fila es la misma en ambos:

| Respuesta | Estado |
|---|---|
| 2xx confirmado | `aceptada` |
| 2xx sin confirmar (solo existe en Amazon) | `rechazada` |
| 401, 403, 429 final, otro 4xx | `rechazada` |
| 5xx, timeout, fallo de red, cualquier otra | `enviada_sin_acuse` |

Cambian solo las palabras del motivo y la regla de qué 2xx confirma. Mercado Libre: todo 2xx. Amazon: `_estado_aceptado` (`app/spapi/precio_write.py:178-190`), es decir 2xx con `submissionId` y `status == "ACCEPTED"`.

Una rama está muerta: el motivo "la plataforma limito el ritmo" (`_acuse`, 318) no se alcanza, porque `_enviar` reintenta siempre el primer 429 y a `_acuse` solo le llega un 429 con `reintento_429=True`.

### 1.2 La guarda redundante

`libro.registra` (242-283) recibe un parámetro `guarda` y lo ejecuta en las líneas 260-261. Su único llamador con guarda es `acciones_amazon.crea_aceptar_amazon` (134-151), que ejecuta `amazon_escritura.aceptar_abierto` (208-220) con `_SQL_ACEPTAR_ABIERTO` (75-82).

### 1.3 Regla 2: búsqueda del mismo patrón en el repo

Búsqueda 1, en `app/` y `tools/`:

```
grep -rnE "class Acuse|def _saneado|def _cuerpo_respuesta|def _texto_precio|status_code in \(401, 403\)|status_code == 429|200 <= .*status_code"
```

Búsqueda 2, llamadas HTTP que escriben:

```
grep -rnE "\.(post|put|patch|delete|request|send)\(" app tools --include=*.py
```

| Hallazgo | Qué es | Decisión |
|---|---|---|
| `meli/promo_write_client.py`, `promos/amazon_escritura.py` | los dos escritores de promociones | **entran** |
| `meli/write_client.py` (PUT de precio; `_texto_precio`, `_acuse`) | cambio de precio, acuse de dos estados (`precio.puerto.Acuse`, `aceptada: bool`) | fuera: otro contrato y otra tabla (`precio_cambio`) |
| `spapi/precio_write.py` (`_estado_aceptado`, `_ack_saneado`), `spapi/precio_mercado.py:681-684` | precio de Amazon | fuera; `_estado_aceptado` ya se comparte y se sigue compartiendo |
| `spapi/write_client.py` | puerta de PATCH y sus reintentos, común a precio y promoción | fuera: no clasifica |
| `ads/client.py` | escritura de Ads con su propia cola | fuera: no es promoción |
| `promos/meli.py:136`, `promos/amazon.py:191` (`_saneado`) | saneado de **lectura**, con conducta distinta | fuera; lo cubre el punto 1.6 de la Etapa 1 |
| `meli/client.py`, `spapi/client.py`, `estimacion_fees.py`, `publicacion_fotos.py`, `jev_juicios.py`, `notifica.py` | lecturas, tokens, avisos | fuera |
| `promos/lectura.py:79` (`_SQL_ACEPTAR_EFECTIVO`) | lectura que apaga el botón en pantalla | fuera: no es guarda de escritura |

## 2. Diseño (`architect`)

### 2.1 Piezas que toca

`api_promos_write` → `acciones` / `acciones_amazon` → `libro.registra` → `acciones.aplicar_accion` → `promo_write_client` o `amazon_escritura.ejecutar_merge` → `libro.sella` → `libro.cierra_por_corrida`.

El estado tiene un solo dueño (`libro.py`, tabla `promo_accion`). La interpretación de la respuesta tiene hoy dos.

### 2.2 Tres formas comparadas

**A (elegida). Módulo hoja `app/promos/acuse.py` con un clasificador y las reglas como datos.** Cada plataforma entrega sus palabras y su regla de 2xx; el mapa estado HTTP → estado de fila existe una sola vez.

```python
EstadoAcusePromo = Literal["aceptada", "rechazada", "enviada_sin_acuse"]

@dataclass(frozen=True)
class AcusePromo:
    estado: EstadoAcusePromo
    codigo: str | None
    motivo: str | None
    cuerpo: Mapping[str, object]
    estado_http: int | None

@dataclass(frozen=True, slots=True)
class ReglasAcuse:
    """Lo único que cambia por plataforma. Sin valores por defecto."""
    sin_tiempo: str
    sin_red: str
    sin_permiso_401: str
    sin_permiso_403: str
    limite_429: str
    fallo_5xx: str
    rechazo_2xx: Callable[[httpx.Response, Mapping[str, object]], str | None]  # None = confirmado
    motivo_4xx: Callable[[Mapping[str, object]], str]

def acuse_de_respuesta(resp: httpx.Response, *, operacion: str, reglas: ReglasAcuse) -> AcusePromo: ...
def acuse_sin_respuesta(exc: httpx.HTTPError, *, operacion: str, reglas: ReglasAcuse) -> AcusePromo: ...
```

- `operacion` es `"POST /seller-promotions/items/MLM1"`, `"DELETE ..."` o `"PATCH listings"`; el código sale como hoy: `f"{operacion} {status}"`, `"... timeout"`, `"... red"`.
- El saneado y la lectura del cuerpo quedan privados en `acuse.py`.
- Todos los campos de `ReglasAcuse` son obligatorios: una plataforma nueva no puede heredar "2xx = aceptada" por olvido.
- `_motivo_del_cuerpo` se queda en `amazon_escritura.py` (es de Amazon). `rechazo_2xx` de Amazon devuelve `None` si `_estado_aceptado(resp)[0]`, y si no `_motivo_del_cuerpo(cuerpo) or "Amazon respondio 2xx sin submissionId ACCEPTED"`.
- Mercado Libre: `rechazo_2xx` devuelve siempre `None`; `motivo_4xx` devuelve "la plataforma rechazo la accion". Se borran `_acuse`, el parámetro `reintento_429` y la rama muerta.
- El transporte, los reintentos y el `logger.info` de timeout y red siguen donde están.

**B. Clase base `ClientePromo` con métodos que cada plataforma sobrescribe.** Descartada: Mercado Libre hace su propio HTTP y Amazon pasa por `SpapiWriteClient`, que ya reintenta 401 y 429 y comparte puerta con el precio. Una base que mande las dos exigiría un adaptador para Amazon y movería el POST fuera de la puerta sellada que vigila `tests/test_arq_precio_m.py`.

**C. Función común que solo devuelve una categoría HTTP; cada plataforma arma su acuse.** Descartada: quedan dos copias de categoría → estado, que es justo la parte que mueve dinero.

A gana porque cada dato tiene un dueño y el llamador solo necesita saber su `operacion` y sus palabras.

**Ciclos de imports:** `acuse.py` importa biblioteca estándar, `httpx` y `app.redaction` (hoja). Lo importan `promo_write_client`, `amazon_escritura`, `acciones` y `libro`; él no importa a ninguno. `app/promos/__init__.py` solo tiene docstring, y `promo_write_client` ya importa `app.promos.modelo`, así que la dirección no es nueva. `libro.py` sigue sin importar módulos de plataforma.

**Un solo camino:** se borra `AcuseAmazon` y el `Protocol` `libro.Acuse`; `sella` recibe `AcusePromo`. `promo_write_client` sigue exportando `AcusePromo` (importado), así que las pruebas actuales no cambian.

**Candados:** `tests/test_architecture.py` no se relaja. Se agregan dos: `AcusePromo(` solo se construye en `app/promos/acuse.py`, y `acuse.py` no importa nada de `app.*` salvo `app.redaction`.

### 2.3 Por qué la guarda sobra

Índice, `migrations/0110_promociones01_acciones.sql:91-93`:

```sql
CREATE UNIQUE INDEX promo_accion_efectiva_unica
    ON promo_accion (platform, promo_ref, clave_oferta, externo, accion)
    WHERE estado IN ('pendiente', 'aceptada', 'enviada_sin_acuse');
```

Guarda, `amazon_escritura.py:75-82`: misma `platform`, `promo_ref = 'discounted_price'`, `clave_oferta = ''`, mismo `externo`, `accion = 'aceptar'`, `estado IN ('aceptada', 'enviada_sin_acuse')`.

Demostración:

1. La fila que se inserta nace `pendiente` (trigger `promo_accion_nacimiento`), con esas mismas cinco columnas de llave: entra en el índice.
2. Toda fila que la guarda encuentra está en `aceptada` o `enviada_sin_acuse`: también está en el índice, con la misma llave. El conjunto de la guarda es un subconjunto del conjunto del índice.
3. Ninguna de las cinco columnas es anulable, así que no hay el hueco de `NULL` en índices únicos. El trigger de transición las declara inmutables.
4. Por lo tanto, siempre que la guarda rechaza, el `INSERT` lanza `UniqueViolation`, que `registra` ya convierte en `AccionDuplicada` (mismo 409) y deshace la transacción igual que hoy.
5. `pendiente`, que la guarda no mira: la resuelve antes `_prepara_oferta` (menos de 5 min → `EsperandoConfirmacion`; 5 o más → cierra la huérfana).
6. Concurrencia: la guarda es un `SELECT` en `READ COMMITTED` y dos clics simultáneos la pasan los dos; el que decide es el índice. La guarda no protege nada ahí.

`0111` solo agrega `actor` y no toca índices; ninguna otra migración menciona `promo_accion`.

Comprobado en el laboratorio sobre `39fff0d0`, con pruebas desechables y la guarda neutralizada en memoria (sin editar código):

```
pruebas p7 + a4 + cierre SIN guarda: 26 passed

                          CON guarda (base)          SIN guarda
pendiente joven           EsperandoConfirmacion      EsperandoConfirmacion
aceptada                  AccionDuplicada            AccionDuplicada
enviada_sin_acuse         AccionDuplicada            AccionDuplicada
rechazada                 alta                       alta
superada                  alta                       alta
observada_activa          alta                       alta
observada_no_activa       alta                       alta
terminada_sin_observar    alta                       alta
dos clics a la vez        1 alta + 1 Duplicada       1 alta + 1 Duplicada
```

**Única diferencia:** el texto. Hoy, "ya hay un Aplicar abierto del SKU 'X': recarga la pantalla". Sin guarda saldría "... para este SKU". Para no perder el SKU, `crea_aceptar_amazon` pasa `sujeto=f"el SKU {externo!r}"`: "ya hay un Aplicar en vuelo o efectivo para el SKU 'X': recarga la pantalla".

Se borran: `aceptar_abierto`, `_SQL_ACEPTAR_ABIERTO`, `AceptarAbierto`, su rama en `_traduce_rechazo`, el parámetro `guarda` de `registra` y la mención en los docstrings.

## 3. Matriz de fallos

Las columnas (1) a (5) son las de `AGENTS.md`. La primera nombra la frontera y su función de entrada.

| Frontera y entrada | (1) A qué nivel se mide y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio a medias | (5) Prueba |
|---|---|---|---|---|---|
| Lecturas previas en Mercado Libre: `acciones.crea_aceptar` / `crea_salir` (modo, observación, referencia) | Modo por plataforma; observación y precio por oferta, que es lo que se escribe | Es SQL: un error sube y no hay fila ni HTTP. Sin observación → `OfertaDesconocida`; sin referencia → `SinReferencia` | Sin base: falla antes de registrar | Modo leído en cada clic; Aplicar exige `live`, Salir no. Reinicio: nada escrito | `test_off_rechaza_aplicar_y_deja_salir`, `test_precio_fuera_de_rango_y_oferta_desconocida` (sin cambio) |
| Lecturas previas en Amazon: `acciones_amazon.crea_aceptar_amazon` / `crea_salir_amazon` | Por SKU: la oferta de Amazon es el SKU | Sin lectura → `SkuDesconocido`; más de 36 h o descuento vigente → 409 | `spapi-diario` sin correr: a las 36 h Aplicar se rechaza; Salir sigue | Igual que arriba | p7 `test_rechaza_el_clic_si_*`, `test_en_off_*` (sin cambio) |
| Alta: `libro.registra` (INSERT + COMMIT) | Por (plataforma, promo_ref, clave_oferta, externo, accion): la llave del índice | Error de base → no hay HTTP. Duplicado → `AccionDuplicada` | El índice es la única guarda del doble Aplicar; el despliegue comprueba que existe y es válido | Reinicio tras el commit: fila `pendiente`, huérfana a los 5 min | nueva: rechazo con `__cause__` `UniqueViolation` en `aceptada` y `enviada_sin_acuse`; dos clics concurrentes; a4 sin cambio |
| Aceptar en Mercado Libre: `acciones.aplicar_accion` → `aceptar` (POST) | Por acción: una llamada, un acuse | Timeout, red, 5xx → `enviada_sin_acuse`, sin reintento. 429: un reintento, si repite `rechazada`. 401/403 → `rechazada`, sin reintento. 2xx vacío → `aceptada` | Sin credenciales: lo arregla 1.6 de la Etapa 1; este bloque no lo cambia | `modo != live` → `ModoPromoNoPermitido` antes de la red. Reinicio: huérfana; no se repite el HTTP | p6 `test_tabla_de_respuestas`, `test_429_*`, `test_segundo_429_*`, `test_5xx_*`, `test_timeout_*`; nueva tabla completa |
| Salir en Mercado Libre: `aplicar_accion` → `salir` (DELETE) | Igual | Igual que aceptar. 4xx añade "puede que ya hayas salido" (`acciones.py:278-287`, sin cambio). 200 vacío → `aceptada` | Igual | Abierto en `off` y `live` | p6 `test_cuerpo_y_params_sellados`, `test_salir_inmediato_*`; nueva tabla completa |
| Poner precio en Amazon: `aplicar_accion` → `envia_amazon` → `ejecutar_merge` | Por acción y SKU | Timeout, red, 5xx → `enviada_sin_acuse`. 401: un refresco; 429: un reintento; si repiten → `rechazada`. **2xx vacío, ilegible o sin `ACCEPTED` → `rechazada`** | Token LWA: fallo de red → `enviada_sin_acuse` (residual 1); rechazo → excepción, fila `pendiente` (residual 2) | `modo != live` rechaza antes de construir el escritor. Reinicio: huérfana | p7 `test_200_accepted_*`, `test_200_con_invalid_*`, `test_5xx_*`; nueva tabla completa (timeout, red, 401, 403, 429, 2xx vacío) |
| Quitar precio en Amazon: igual, `accion = salir` | Igual | Igual | Igual | Único PATCH abierto en `off` (`_es_merge_de_reversa`, sin cambio) | p7 `test_salir_manda_*`, `test_en_off_*`; nueva tabla completa |
| Sello: `libro.sella` (UPDATE) | Por fila, solo si sigue `pendiente` | Error de base: queda `pendiente`, sin repetir HTTP | Fila ya cerrada como huérfana: avisa en log y no supera la contraria | Reinicio entre HTTP y sello: huérfana a los 5 min; la lectura siguiente muestra la verdad | p6 `test_doble_clic_*`, `test_huerfana_*`; a4 (sin cambio) |
| Cierre: `cerrar_acciones_por_observacion` / `cerrar_acciones_amazon_por_observacion` | Por oferta, una transacción cada una | No lee la respuesta HTTP: lee `estado`, cuyo vocabulario no cambia | Ingesta caída: nada se cierra ni se marca perdido | Sin cambio de código | `test_promociones03_cierre.py`, p6 y p7 cierre (sin cambio) |

Un acceso rechazado (401/403) queda `rechazada`: no bloquea el siguiente intento ni marca la oferta como perdida.

## 4. PR de código

Un solo PR, sin migraciones. Cada unidad es un commit con la suite de promociones en verde.

| Unidad | Qué hace | Rojo antes → verde después |
|---|---|---|
| U0 | `tests/test_promos_acuse.py`: tabla estado/cuerpo/excepción → (`estado`, `codigo`, `motivo`, `cuerpo`, `estado_http`) para POST, DELETE y los dos PATCH, con literales tomados de la base, entrando por `acciones.aplicar_accion` | Caracterización: **verde en la base** y sigue verde. No demuestra el cambio; demuestra que no cambió la conducta |
| U1 | crear `app/promos/acuse.py`; Mercado Libre lo usa | candado "`AcusePromo(` solo en `acuse.py`": rojo → verde al cerrar U2 |
| U2 | Amazon lo usa; borrar `AcuseAmazon` y `libro.Acuse`; ajustar anotaciones en `acciones`, `acciones_amazon`, `libro` | el mismo candado queda verde |
| U3 | quitar la guarda; `sujeto` con SKU | "`aceptar` con fila efectiva se rechaza por `UniqueViolation` y nombra el SKU": rojo en la base (hoy lo rechaza la guarda) → verde |
| U4 | candados en `test_architecture.py` | incluidos en U1-U3 si salen más claros ahí |

U1 y U2 se pueden entregar en el mismo commit si el candado no puede quedar rojo entre ambos.

**Paridad entrada → salida.** Además de U0, un volcado desechable (en `.tmp-ao/`) recorre estados 200, 201, 204, 302, 400, 401, 403, 404, 409, 429, 500, 503, por cuerpos vacío, HTML, JSON de lista, JSON con NUL y decimales, `ACCEPTED`, `INVALID`, más timeout y error de red, y escribe el acuse de cada combinación y plataforma. Se corre antes y después; el `diff` debe salir vacío y se pega en el PR.

**Comandos** (laboratorio; cero llamadas reales porque todo escritor recibe `MockTransport`):

```bash
export ORBIT_TEST_DSN=postgresql://orbit@127.0.0.1:55449/postgres
python -m pytest tests/test_promos_acuse.py tests/test_promociones0*.py tests/test_api_promos_write.py \
  tests/test_architecture.py tests/test_arq_precio_m.py -q
```

Base de `39fff0d0` en los archivos p6, p7, a4, cierre, `test_arq_precio_m` y `test_architecture`: 181 passed, 2 skipped. CI completo en verde antes del merge.

**Al empezar, sobre el `master` ya con la Etapa 1:** volver a medir las líneas y revisar estos cruces.

- 1.6, "un solo hogar" para `_saneado`: si la Etapa 1 ya lo creó con la misma conducta que la versión de escritura, `acuse.py` lo importa en vez de definirlo. Los saneados de lectura no sirven: tratan distinto `Decimal`.
- 1.6, construir el cliente antes de registrar la fila (`acciones.py:~217`): puede cambiar cómo llega el cliente a `aplicar_accion`; este plan solo toca ahí anotaciones.
- 1.4, `Retry-After: 0` (`app/http_base.py:~22`): el reintento de Mercado Libre usa `espera_429`; `acuse.py` no lo toca.
- 1.3 y 1.6, textos y JavaScript: los valores de `estado` no cambian.

### 4.1 Despliegue separado y comprobación

1. Requisito: Etapa 1 desplegada y comprobada. No desplegar junto con 2.4 ni entre las 00:00 y 01:20 UTC del 2026-12-30.
2. Antes, solo lectura (`docs/evidencia/arreglos-01/lee_prod.sh`):

```sql
SELECT i.indisvalid, pg_get_indexdef(i.indexrelid)
  FROM pg_index i WHERE i.indexrelid = 'public.promo_accion_efectiva_unica'::regclass;
SELECT platform, accion, estado, count(*) FROM promo_accion GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
```

Si el índice falta, no es válido o su definición difiere de la sección 2.3, **no se despliega**.

3. `tools/despliegue/desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh` según `docs/DEPLOY.md`, por `ssh goncloud`. Sale 75 sin cambiar nada mientras corre `spapi-diario.sh`; se repite al terminar.
4. Después, solo lectura: `/health` 200; `docker exec orbit-app-1 python -c "import app.promos.acuse, app.promos.acciones, app.promos.acciones_amazon"`; `/promociones` con los mismos datos y botones que antes; el conteo de `promo_accion` sin cambios que no expliquen clics de David; siguiente corrida de `promos_meli` y de Amazon en `ok`.
5. **No se pulsa Aplicar ni Salir, ni se hace POST a `/api/promos`.** La escritura real no tiene caso vivo en esta comprobación y el cierre debe decirlo así.

Reversa: `tools/despliegue/rollback.sh`; no hay migración ni datos nuevos.

## 5. Notas P2 y residuales (regla 4)

Todos existen en `39fff0d0` y este bloque los conserva. Van al issue de seguimiento y al `PENDIENTE` del cierre.

1. **Amazon, token LWA con timeout:** se sella `enviada_sin_acuse` aunque el PATCH nunca salió. Bloquea otro Aplicar hasta la siguiente lectura. Conservador, no mueve dinero.
2. **Amazon, token LWA rechazado:** `SpapiAuthError` no es `httpx.HTTPError`; la petición falla y la fila queda `pendiente` 5 minutos.
3. **NUL en un cuerpo que no es JSON, o en una llave:** el saneado no lo quita, `jsonb` lo rechaza, `sella` falla y la fila queda huérfana.
4. **Amazon, 2xx vacío o ilegible:** se marca `rechazada` aunque Amazon pudo aplicar el cambio. Es la regla sellada por la sonda S7; la lectura de Listings muestra el precio real, pero la fila ya es terminal.
5. **Los escritores de precio** (`meli/write_client.py`, `spapi/precio_mercado.py`) siguen con su clasificación propia: otro contrato.
6. **Reintentos:** siguen en dos sitios distintos (cliente de MeLi y `SpapiWriteClient`); unificarlos tocaría el precio.
7. Un `INSERT` rechazado por el índice consume un número de `id`: queda un hueco, sin efecto.

## 6. Veredicto de revisión independiente (Opus)

**APROBADO en ronda 1, sin P0/P1 ni cambios requeridos.**

- Revisor: Opus. Corrida `3f3737f6-4a19-4ac0-b3e7-1a25703185e8`.
- Commit revisado: `6e955d97eec1832aac1b56a69a29009be28a918c`.
- Texto de la salida del revisor que conserva el registro de la corrida (llega truncado): «**El plan del PR 946 está listo por mi parte: lo apruebo sin cambios requeridos.** Pero el veredicto no quedó publicado en GitHub ni registrado en Orchestrator.»

**Nota operativa.** Al revisor se le denegó el permiso de `gh api` y `ao review submit` en Windows, así que el veredicto no está como revisión en GitHub y la corrida figura `failed` (`turn_ended_without_submit`). Se toma textual de su salida. Lo registra el autor del plan por encargo del coordinador.

**Notas opcionales para el PR de código** (resumen transmitido por el coordinador):

1. U0 no puede comprobar `estado_http` entrando solo por `acciones.aplicar_accion`, porque esa función no lo devuelve ni lo guarda. Cubrirlo con el volcado de paridad.
2. El candado que solo deja a `acuse.py` importar `app.redaction` choca con la opción de tomar el saneado compartido de la Etapa 1. Ajustarlo al implementar.
3. Agregar `EstadoAcuseAmazon` a la lista de lo que se borra.
