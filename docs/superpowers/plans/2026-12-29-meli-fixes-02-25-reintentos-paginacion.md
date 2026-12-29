# MELI FIXES 02 · Etapa 2 · Bloque 2.5: una sola política de lectura y un paginador común

Hoy hay tres bucles que reintentan las lecturas a Mercado Libre y siete que recorren páginas. Este bloque deja **un bucle de reintentos y uno de páginas**, en un módulo sin dependencias. Cada lector solo declara sus números y su regla de parada. No cambia el comportamiento: las mismas respuestas producen las mismas peticiones, las mismas esperas, los mismos errores y las mismas filas. Solo lecturas; no escribe en ninguna plataforma.

- **Base medida:** `bd16cddd` (`master` con PR C integrado). El encargo cita `2284e6f1`, que no existe en el repositorio ni en `origin`.
- **Orden:** el código se integra después de que la Etapa 1 esté desplegada y comprobada, y después de 2.1 y 2.2.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Estado actual

### 1.1 Reintentos de lectura

| | `ClienteMeli._enviar` (`app/meli/client.py:156-213`) | `FuenteMeliAds._get` (`app/meli_ads/fuente.py:141-176`) | `LectorMeli._dict` y `_lista` (`app/promos/meli.py:254-315`) |
|---|---|---|---|
| Intentos | 3 | 5 (cliente con `max_intentos=1`) | 3 (cliente con `max_intentos=1`) |
| Espera sin `Retry-After` | 0.5, 1 | 2, 4, 8, 16 | 2, 4 |
| Espera pedida sobre el tope | corta y cierra el cliente (tope 60 s) | recorta a 90 s y reintenta | recorta a 90 s y reintenta |
| Presupuesto de la corrida | 300 s | no tiene | no tiene |
| Sin reintento | 401 y todo lo que no sea 429, 5xx o red | 401, 403, 400 | 401, 403, 400, 404 y 200 con contrato roto |
| Al agotarse | error | error, corrida fallida | `_dict`: fallida. `_lista`: salta la publicación |

Las otras lecturas (estimación, catálogo, precio de mercado, reputación, envíos) usan la política del cliente.

### 1.2 Paginadores

| Lector | Cursor | Ante página incompleta, repetida o tope de páginas |
|---|---|---|
| `ClienteMeli.items_seller` (`client.py:271-315`) | `scroll_id` | acepta parcial: `(ids, True)` |
| `FuenteMeliAds._pagina` (`fuente.py:178-233`) | `offset` = filas leídas | **aborta** |
| `LectorMeli._promociones` (`promos/meli.py:317-354`) | `offset` + 50 fijo | **aborta** |
| `LectorMeli._items_promocion` (`promos/meli.py:356-381`) | `search_after` | **aborta** por forma rota o tope de páginas |
| `reputacion._pagina` (`reputacion.py:250-286`) | `offset` += tamaño de página | acepta parcial: `(items, True)`; `None` si la primera página no trae la lista |
| `reputacion._reviews_completas` (`reputacion.py:152-186`) | `offset` += tamaño de página | acepta parcial: conserva lo leído |
| `envios._recorrer_busqueda` (`envios/meli_ingesta.py:87-119`) | `offset` = filas leídas | acepta parcial con aviso; **aborta** si falta `results` |

`client._total_valido` y `fuente._total_pagina` son la misma validación escrita dos veces.

## 2. Diseño (`architect`)

### 2.1 Forma A: la política vive dentro del cliente

```python
class ClienteMeli:
    def __init__(self, creds, *, politica: PoliticaLectura = CLIENTE, dormir=time.sleep): ...
    def get(self, path, params) -> tuple[dict, datetime]: ...      # reintenta según politica
    def paginar(self, path, params, paso, max_paginas) -> Fin: ... # método nuevo
# fuente y promos crean su ClienteMeli con su política y borran sus bucles.
```

Es la que menos le pide a quien llama. Se descarta por dos pruebas existentes, que en la Etapa 2 no deben cambiar:

- `tests/test_meli_ads_ingesta.py` inyecta un cliente falso que solo tiene `get`, `ultimo_estado` y `ultimo_retry_after`, y espera que la fuente se recupere de un 429. Con el bucle dentro del cliente, el falso dejaría de reintentar.
- `tests/test_arq_precio_m.py::test_cliente_meli_solo_expone_get` fija los métodos de `ClienteMeli`. Un `paginar` nuevo lo rompe.

### 2.2 Forma B (elegida): módulo puro y lectores que declaran

`app/meli/lectura.py` no importa nada de `app/`. Es el único dueño del cálculo de la espera y de los dos bucles.

```python
@dataclass(frozen=True)
class PoliticaLectura:
    intentos: int
    base_s: float                      # espera = max(base_s * 2**k, anunciada)
    tope_s: float
    al_exceder: Literal["cortar", "recortar"]
    definitivos: frozenset[int] = frozenset()   # estados que un lector no reintenta

@dataclass
class Presupuesto:
    total_s: float
    gastado_s: float = 0.0

class Reintentable(Exception):  # estado: int | None, anunciada: float | None, causa: Exception
class Agotada(Exception):       # fallo: Reintentable
class SobreTope(Exception):     # fallo: Reintentable
class SinPresupuesto(Exception):

def reintentar(intentar: Callable[[], T], politica: PoliticaLectura, *,
               dormir: Callable[[float], None],
               presupuesto: Presupuesto | None = None) -> T: ...

@dataclass(frozen=True)
class Fin:
    corte: str | None = None           # None = lectura completa

def paginar(pedir: Callable[[Mapping], R], params: Mapping,
            paso: Callable[[R], Mapping | Fin], *, max_paginas: int) -> Fin:
    """Pide, deja que `paso` acumule y devuelva los params siguientes o `Fin`.
    Al pasar de `max_paginas` devuelve Fin("limite_max_paginas")."""

def total_valido(valor: object) -> int | None: ...
```

En `app/meli/client.py`, junto a los errores que traduce (así `lectura.py` no los importa y no hay ciclo):

```python
class LecturaFallida(Exception):  # estado, causa: ReputacionError, definitiva: bool

def leer_con_reintentos(cliente, pedir: Callable[[], tuple[T, datetime]],
                        politica: PoliticaLectura, *, dormir) -> T: ...
```

Es una función de módulo, no un método. Deja pasar `PaseVencidoError`, lee `ultimo_estado` y `ultimo_retry_after`, lanza `LecturaFallida(definitiva=True)` si el estado está en `definitivos` y `Reintentable` en los demás casos.

Cada lector declara:

| Lector | Política | Traduce |
|---|---|---|
| `ClienteMeli` | `PoliticaLectura(max_intentos, backoff_base, max_retry_after, "cortar")` + `Presupuesto(presupuesto_espera)` | `SobreTope` y `SinPresupuesto` → `EsperaExcesivaError` y `espera_agotada = True`; `Agotada` → `ReputacionError` |
| `FuenteMeliAds` | `(5, 2.0, 90.0, "recortar", {400, 401, 403})` | todo → `FuenteMeliAdsError` |
| `LectorMeli` | `(3, 2.0, 90.0, "recortar", {200, 400, 401, 403, 404})` | `_dict` → `PromosError`; `_lista` → `PromosError` (401, 403, 200) o `_NoLeida` (400, 404, agotada) |

Reglas del cambio:

- Los constructores de los tres conservan sus parámetros. Los textos de error no cambian.
- `ClienteMeli` pasa `dormir=time.sleep` en cada llamada, no como valor por defecto, para que las pruebas que sustituyen `app.meli.client.time.sleep` sigan funcionando.
- `_enviar` sigue siendo el único camino a la red. Los 401 y los 4xx no reintentables salen de `intentar` sin pasar por `Reintentable`.
- Los siete paginadores conservan nombre, firma y retorno. Cada uno queda como `paso` + `paginar` + una línea que dice qué hace con `Fin.corte`: levantar (abortan) o devolver `corte is not None` (parciales). Las reglas propias de cada uno (identidad repetida, total cambiante, fecha anterior a la ventana, `offset` fijo de promociones) se quedan en su `paso`.
- La validación de `reputacion._pagina` (`isinstance(total, int)`) no se cambia a `total_valido`: aceptaría distinto.

No se hace un paginador con banderas (`cursor=`, `duplicados=`, `al_truncar=`). Los siete difieren en demasiados detalles y las banderas solo las usaría un lector cada una.

**Política única, números distintos.** El algoritmo y la regla de espera quedan en un solo lugar. Los intentos, la base, el tope y "cortar o recortar" siguen como hoy. Igualarlos (por ejemplo, que anuncios y promociones corten sobre el tope y usen presupuesto) cambiaría resultados y queda fuera de un refactor que conserva el comportamiento.

### 2.3 Clientes de escritura

`write_client.py`, `promo_write_client.py` y `spapi/write_client.py` conservan sus bucles. Solo `_espera_retry_after` es idéntico en los dos de MeLi (con `_ESPERA_429_DEFAULT = 1.0` y `_ESPERA_429_MAX = 60.0`). Pasa a `app/http_base.py` como `espera_429(resp)` junto con las dos constantes, y ambos módulos la importan con su nombre actual. No puede quedarse en `write_client` porque solo `app/cli.py` puede importarlo. El de Amazon no se toca.

## 3. Matriz de fallos (`AGENTS.md`)

"Igual" significa igual que en la base. **V** = vecino apagado o su lectura falla. **R** = cambio de modo, cierre del día o reinicio a la mitad. Ningún lector tiene modos propios.

| Frontera | (1) Nivel | (2) Timeout, 429/5xx, 401/403, vacío o incompleto | (3) V | (4) R | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Petición de `ClienteMeli` | petición; presupuesto por corrida (un cliente) | red, 429, 5xx: 3 intentos. `Retry-After` > 60 s o más de 300 s acumulados: `EsperaExcesivaError` y cliente cerrado. 401: `PaseVencidoError`. Otro 4xx: error sin reintento | sin archivo de pase: `ReputacionError` antes de la red | el presupuesto vive en memoria; reiniciar lo pone en cero, como hoy | `test_meli_fixes_01_c.py`, `test_meli_fixes_02_c.py` (`ClienteMeli.get`, `get_lista`) |
| Anuncios | petición; atomicidad por corrida | 5 intentos, recorte a 90 s. 400/401/403: aborta al instante. Sin total, total que cambia, identidad repetida, de más o de menos: aborta. 0 campañas o 0 anuncios: aborta | contabilidad no interviene | red primero, una transacción al final; reiniciar no deja filas | `test_meli_ads_ingesta.py` (`ingestar_meli_ads`) |
| Promociones, lecturas 1 y 2 | petición; corrida | 3 intentos, recorte a 90 s. 401/403/400/404/200 roto: aborta. `results` nulo con `total=0`: lista vacía. Truncada: aborta | catálogo vacío: lectura 3 sin publicaciones | igual: `ok=false` sin filas si falla | `test_promociones01_p3_meli.py` (`ingesta_promos`) |
| Promociones, lectura 3 | publicación; umbral por corrida | 400/404 o intentos agotados: salto `publicacion_sin_leer` en `rows_skipped`. Más de 5 seguidas o más del 20 %: aborta. 401/403: aborta | igual | igual | `test_promociones01_p3_meli.py`, `test_promociones02_c_ingesta.py` (`ingesta_promos`) |
| Scan de publicaciones | corrida | forma rota, total cambiante, scroll ausente, página sin ids nuevos o 50 páginas: parcial. Error HTTP: se propaga | catálogo conserva los ausentes; reputación anota el salto | sin estado entre corridas | `test_reputacion.py` (`items_seller`), `test_precio02_meli_catalogo.py` (`catalogo.main`) |
| Reseñas por publicación | publicación | incompletas: se guarda lo leído y salto "resenas incompletas". Error: salto del artículo; 5 seguidos abortan. 401: hoy cuenta como fallo de artículo, igual. Espera excesiva: aborta | igual | una transacción para toda la corrida | `test_reputacion.py` (`ejecuta_snapshot`) |
| Reclamos | vendedor, día | sin lista o truncado: `disputas_*` NULL y salto. Error: corrida fallida sin filas | igual | igual | `test_meli_fixes_02_c.py`, `test_reputacion.py` (`ejecuta_snapshot`) |
| Preguntas | vendedor | sin lista o truncado: aborta la corrida, no se guarda nada | igual | igual | `test_reputacion.py` (`fetch_questions`, `ejecuta_snapshot`) |
| Búsqueda de órdenes | corrida | página vacía antes del total o tope de páginas: escribe lo leído, `ok=false`, `paginacion_incompleta:<causa>`. Sin `results`, 401 o error: corrida fallida | sin `dias_cierre`: falla antes de la red | escritura y sello en una transacción | `test_envios_meli_ingesta.py` (`main`, `ejecutar_ingesta`) |
| Envío por envío (sin cambios) | envío | salto `envio_no_leido`; 401 aborta; espera excesiva corta y cuenta lo que falta | igual | igual | `test_envios_meli_ingesta.py` |
| Estimación y precio de mercado (consumen los errores) | publicación u oferta | mismos tipos de error y mismo `ultimo_estado`; 404 de promociones sigue siendo "sin oferta"; `meli_espera_agotada` igual | igual | igual | `test_meli_fixes_02_c.py`, `test_precio02_mercado_meli.py` |
| Clientes de escritura | petición | un reintento de 429 con 1 s por defecto y tope 60 s; 5xx y red sin reintento. Solo se mueve el ayudante | igual | igual | `test_ola_a1_invariantes.py`, `test_precio_write.py`, `test_promociones01_p6_aplicar.py` |

## 4. PR, pruebas, despliegue y comprobación

### 4.1 Un PR de código, en unidades verificables

1. Captura de paridad sobre la base (4.2).
2. `app/meli/lectura.py` y `ClienteMeli` (reintentos y `items_seller`).
3. `leer_con_reintentos`, anuncios y promociones.
4. Los demás paginadores: reputación, reseñas y envíos.
5. `espera_429` en `http_base`.
6. Prueba de estructura y segunda captura de paridad.

Después de cada unidad corren sus pruebas de la matriz, sin cambiar lo que esperan.

### 4.2 Paridad: misma entrada, misma salida

Un guion temporal en `.tmp-ao/` (no se commitea) sirve respuestas fijas con `httpx.MockTransport` y ejecuta las entradas reales: `ingestar_meli_ads`, `ingesta_promos`, `ejecuta_snapshot`, `envios.meli_ingesta.main`, `catalogo.main`, `estimacion_ingest.ejecutar_ingesta` y `MercadoMeli.estado_vivo` de precio de mercado. Por escenario registra la secuencia de peticiones con sus parámetros, las esperas, el resultado o el tipo y texto del error, las filas escritas (sin ids ni horas) y `ok`/`rows_skipped`/`skip_reason`.

Escenarios por lector: éxito de varias páginas; 429 con `Retry-After` 0, 7, 61 y 3600; 503 agotado; error de red; 400, 401, 403 y 404; 200 no JSON; primera y segunda página sin lista; página vacía antes del total; página repetida; total que cambia; tope de páginas.

Se corre en la base y en la rama. Las dos salidas deben ser idénticas; el `diff` vacío y el guion quedan en un comentario del PR.

### 4.3 Prueba en rojo y en verde

Una prueba en `tests/test_architecture.py`: en `meli/client.py`, `meli_ads/fuente.py`, `promos/meli.py`, `reputacion.py` y `envios/meli_ingesta.py` no queda ningún `range(...)` sobre intentos o páginas. Falla en la base y pasa al final. El PR muestra ambas salidas. No se agregan más pruebas salvo que la paridad descubra un caso sin cubrir.

Luego: pre-commit, suite completa comparada contra las fallas de la base y CI en verde.

### 4.4 Despliegue y producción

Auditoría del conjunto de la Etapa 2 por Opus, `desplegar.sh --ensayo`, `desplegar.sh` y `checklist.sh`. Después, solo lectura: la primera corrida posterior de `meli_ads_detalle`, `promos_meli`, `reputacion_meli`, `envios_meli`, catálogo y estimación en `ingest_run`, comparando `ok`, `rows_written`, `rows_skipped` y `skip_reason` con las tres anteriores de cada fuente. Cada diferencia se explica. Una corrida sana no ejercita 429 ni truncados: esos quedan probados solo con red simulada y el cierre lo dirá.

**Vuelta atrás:** revertir el commit. No hay migración ni datos nuevos.

## 5. Revisión independiente

**Revisor:** Claude Opus (`claude-code / opus`).

**Ronda 1** (sobre `1bf215034a62c6d4b74b8b8963869cd1263b1881`, corrida `5971a983-954b-40c0-a2be-3d929bedc0c1`): **Aprobado, sin cambios requeridos** (0 P0/P1 abiertos). Confirmó que los tres bucles de reintento, los siete paginadores y la matriz de fallos coinciden con el código y conservan intentos, esperas y topes.

Sugerencias opcionales para el PR de código (no bloquean):

1. Dejar escrito en `reintentar` que `cortar` no aplica con un solo intento, y que con más intentos se evalúa antes del agotamiento.
2. Cubrir en la prueba de estructura también los bucles `while` (como el de `_reviews_completas`), no solo `range(...)`.
3. Conservar los retornos propios de `_reviews_completas` y de envíos.

Nota operativa: la sesión de Opus en Windows tuvo un rechazo de permiso en `gh api` y `ao review submit`; el veredicto se tomó textual de su salida.
