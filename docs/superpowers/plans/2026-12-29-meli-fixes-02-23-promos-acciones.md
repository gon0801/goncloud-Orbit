# MELI FIXES 02 · Etapa 2 · Bloque 2.3: un solo camino para crear y cerrar acciones de promoción

Camino de dinero. Unifica en un módulo lo que Mercado Libre y Amazon repiten al crear y al cerrar una fila de `promo_accion`, y decide cuál de las dos formas de cerrar es la correcta. Sin migraciones, sin cambios de crontab, de modos ni de pantallas.

- **Base medida:** `65a667d0` (el código de promociones es el de `864667f2`).
- **Orden:** el código se programa después de que 2.2 esté integrado (también toca `promos/acciones.py`) y se integra después de que la Etapa 1 esté desplegada y comprobada.
- **Despliegue:** propio, separado de cualquier otro bloque, en especial de 2.4.
- **Red simulada:** ninguna prueba, comprobación ni arnés crea, cambia ni cancela una promoción real.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Estado actual

### Qué está repetido

| Responsabilidad | Mercado Libre (`acciones.py`) | Amazon (`acciones_amazon.py`) |
|---|---|---|
| Transacción de alta, huérfana previa, `INSERT`, índice único → `AccionDuplicada` | `crea_aceptar` `:334-355`, `crea_salir` `:384-405` | `crea_aceptar_amazon` `:141-174`, `crea_salir_amazon` `:195-214` |
| Validar la corrida, cerrar huérfanas, agrupar, margen de 2 min, escribir el veredicto | `:647-733` | `:258-351` |

`acciones_amazon.py` importa seis nombres privados de `acciones.py`: `_SQL_CIERRA_ACCION`, `_SQL_CIERRA_HUERFANA`, `_SQL_PENDIENTES_VIEJAS`, `_ahora_utc`, `_firma`, `_prepara_oferta`. Además, `aplicar_accion` (`acciones.py:471-494`) arma dentro las reglas de envío de Amazon.

Las reglas de cada plataforma sí son distintas (qué se valida antes del clic, qué evidencia permite juzgar) y no se unifican.

### La divergencia del cierre, reproducida

Sonda desechable sobre la base, con PostgreSQL de pruebas y sin red: tres ofertas `aceptada` (A, B, C) y una `pendiente` huérfana. Justo después de que el cierre lee las acciones efectivas, otra conexión marca B como `superada`, que es lo que hace un «Salir» de David mientras corre la ingesta.

```
meli       excepcion: RestrictViolation ... estado superada es terminal y no se modifica.
  huerfana: terminada_sin_observar   A: observada_activa   B: superada   C: aceptada
amazon_mx  excepcion: RestrictViolation ... estado superada es terminal y no se modifica.
  huerfana: pendiente                A: aceptada           B: superada   C: aceptada
```

Amazon revierte todo, huérfana incluida. Mercado Libre conserva lo anterior, pero la excepción corta el ciclo y C no se procesa.

### Producción (solo lectura, 2026-12-29 07:35 UTC)

`promos_escritura` está en `live` para `meli`, `amazon_mx` y `amazon_us`. `promo_accion` tiene **cero filas**. Hay 7 corridas de promociones por plataforma en 7 días, todas `ok`. No hay historial que migrar, ni caso vivo del cierre, y **cualquier clic en la pantalla escribiría de verdad**.

## 2. Decisión: el cierre es una transacción por oferta

La unidad que debe ser atómica es el grupo de una oferta: sus acciones anteriores pasan a `terminada_sin_observar` y la última recibe su veredicto. A medias, una acción anterior quedaría como «la última» y se juzgaría con una foto que no le toca. Entre ofertas distintas no hay ninguna relación que proteger.

| Criterio | Todo en una transacción (Amazon hoy) | Una por oferta (elegida) |
|---|---|---|
| Fallo parcial | Una fila rechazada revierte todas las ofertas y las huérfanas | Lo ya juzgado queda; lo demás se reintenta |
| Dinero en riesgo | Acciones que ya se podían cerrar siguen `aceptada`, y una `aceptada` de `aceptar` bloquea un nuevo «Aplicar» de ese SKU | El bloqueo se limita a lo que de verdad falta por juzgar |
| Consistencia de lectura | No la mejora: en `READ COMMITTED` cada consulta ve lo último confirmado | Igual |
| Candados | Retiene las filas de todas las ofertas; un «Salir» que ya llegó a Amazon espera para sellar | Retiene solo una oferta |
| Idempotencia y reintento | La siguiente lectura repite todo | La siguiente lectura solo toma lo que sigue `aceptada` o `enviada_sin_acuse` |
| Durabilidad con `autocommit=False` (el motivo escrito en el código) | La da `tx_durable` | La da `tx_durable` |

Una transacción por oferta no basta, como muestra la sonda. El `UPDATE` de cierre gana además la guarda `AND estado IN ('aceptada', 'enviada_sin_acuse')`: si otro proceso ya superó la fila, afecta cero filas, no dispara el trigger y el ciclo sigue. `cuenta` suma por `rowcount`.

No se agrega `try/except` por oferta. Con la guarda no queda un rechazo conocido propio de una fila; conexión caída o permiso negado deben detener el cierre y subir, como hoy.

## 3. Diseño (`architect`)

### Forma A (elegida): el libro como módulo hoja, cada plataforma lo llama

```
promos/amazon.py ──► acciones_amazon ──┐
                          ▲            ▼
promos/meli.py ─────► acciones ──────► libro ──► promo_accion   (único que la escribe)
api_promos_write ──►  (fachada y reglas MeLi)
```

`app/promos/libro.py` (nuevo). No importa ningún módulo de plataforma:

```python
# Excepciones del camino (se mudan aquí): AccionNoPermitida, AccionDesconocida,
# AccionYaSellada, AccionDuplicada, OfertaDesconocida, PrecioFueraDeRango,
# EsperandoConfirmacion.

Veredicto = Literal["observada_activa", "observada_no_activa", "terminada_sin_observar"]

@dataclass(frozen=True, slots=True)
class Alta:            # lo que se va a insertar
    plataforma: Plataforma
    promo_ref: str
    clave_oferta: str
    externo: str
    accion: Literal["aceptar", "salir"]
    modo: str
    actor: str
    precio: Decimal | None = None
    ventana: tuple[dt.datetime, dt.datetime] | None = None

@dataclass(frozen=True, slots=True)
class Accion:          # fila leída
    id: int; plataforma: str; promo_ref: str; clave_oferta: str; externo: str
    accion: str; estado: str; modo: str; precio_pedido: Decimal | None
    ventana_inicio: dt.datetime | None; ventana_fin: dt.datetime | None
    sellada_en: dt.datetime | None; creada_en: dt.datetime

@dataclass(frozen=True, slots=True)
class Corrida:
    id: int; plataforma: str; started_at: dt.datetime

class Acuse(Protocol):
    estado: str; motivo: str | None; cuerpo: Mapping[str, object]

Juez = Callable[[psycopg.Connection, Corrida, Accion, dt.datetime], Veredicto | None]
# 4º argumento: el sello efectivo (sellada_en o creada_en). None = sin evidencia, no se toca.

def ahora_utc(ahora: dt.datetime | None) -> dt.datetime
def firma_de(actor: str | None) -> str
def modo_actual(conn, plataforma: str) -> str
def registra(conn, alta: Alta, momento: dt.datetime, *, sujeto: str,
             guarda: Callable[[], None] | None = None) -> int
def lee_accion(conn, accion_id: int) -> Accion | None
def sella(conn, accion_id: int, accion: str, acuse: Acuse, momento: dt.datetime) -> bool
def cierra_por_corrida(conn, run_id: int, *, fuentes: tuple[str, ...], fuente_ajena: str,
                       juez: Juez, ahora: dt.datetime | None = None) -> dict
```

- **`registra`** es dueña de la transacción: huérfana de la oferta, superar la `salir` sin acuse, `guarda` (solo la usa Amazon para `aceptar_abierto`), `INSERT` y traducción del índice único. El mensaje se arma con la acción y `sujeto` (`esta oferta` / `este SKU`), letra por letra como hoy. La moneda sale de `moneda_de`.
- **`cierra_por_corrida`** es dueña de todo el cierre: corrida válida, huérfanas en su transacción, grupo por `(promo_ref, clave_oferta, externo)`, margen de 2 minutos contra `started_at`, llamada al juez fuera de la transacción y una transacción por grupo. En Amazon `promo_ref` y `clave_oferta` son constantes, así que agrupa igual que hoy por SKU.
- **`acciones.py`** conserva las reglas de MeLi, `aplicar_accion`, `cambia_modo_promos` y la única importación de `promo_write_client`. Reexporta las excepciones y `modo_actual`, que ya son su interfaz pública: el router y las pruebas no cambian.
- **`acciones_amazon.py`** conserva las reglas de Amazon, el juez (lectura de Listings, 36 h, margen contra la lectura) y gana `envia_amazon(accion: Accion, moneda, cliente) -> AcuseAmazon` con lo que hoy vive en la rama Amazon de `aplicar_accion`. Importa solo nombres públicos.
- **Modo:** `libro.modo_actual` usa `app.db.settings_vigentes` y el `modo_promos_escritura` de `promos/modo_config.py` (2.2). Si 2.2 queda en Draft, lo toma de `config_write`.

### Forma B (descartada): un puerto por plataforma y un registro en el núcleo

```python
class PuertoPromo(Protocol):
    def valida_aceptar(self, conn, pedido: PedidoAceptar, momento) -> Alta
    def valida_salir(self, conn, pedido: PedidoSalir, momento) -> Alta
    def envia(self, accion: Accion, cliente) -> Acuse
    def juzga(self, conn, corrida, accion, sellada) -> Veredicto | None

ADAPTADORES: dict[str, PuertoPromo] = {"meli": Meli(), "amazon_mx": Amazon(), "amazon_us": Amazon()}
def crea_aceptar(conn, pedido: PedidoAceptar) -> int
```

Se descarta:
- Los pedidos no tienen la misma forma (MeLi: promoción, oferta y precio; Amazon: SKU, precio y ventana). Una sola entrada exige un tipo unión y cambia las firmas del router y de las pruebas.
- Un registro y cuatro métodos para dos implementaciones que solo comparten la transacción y el ciclo de cierre.
- El adaptador de MeLi importaría `promo_write_client` desde otro módulo y habría que mover el candado de `test_arq_precio_m.py`.

### Cambios de comportamiento (todo lo demás se conserva)

| Cambio | Antes | Después |
|---|---|---|
| Cierre de Amazon | una transacción por corrida | una por oferta |
| Fila superada durante el cierre | excepción que corta o revierte | se salta; `cuenta` no la suma |
| `cerrar_acciones_por_observacion` | aceptaba también corridas de Amazon y las juzgaba con reglas de MeLi; ningún llamador lo hace | las rechaza con `no es una corrida de promociones` |

Se conservan mensajes, códigos HTTP, orden de validaciones, estados, forma del dict de cierre, cuerpos enviados y el grafo de estados del trigger.

## 4. Matriz de fallos (`AGENTS.md`)

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio o reintento | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Escritura en Mercado Libre (`POST`/`DELETE`) | por oferta y por clic | timeout, red o 5xx: `enviada_sin_acuse`, sin reintento. 429: un reintento; si sigue, `rechazada`. 401/403 y otros 4xx: `rechazada`. Cuerpo ilegible: se guarda saneado y manda el código HTTP | token o cliente que no se puede construir: la excepción sube, la fila queda `pendiente` y vence como huérfana | el modo es el sellado en la fila. «Salir» funciona en `off`. Fila ya no `pendiente`: `AccionYaSellada`, sin HTTP | `crea_*` + `aplicar_accion`: `test_tabla_de_respuestas`, `test_429_reintenta_una_vez_honrando_retry_after`, `test_timeout_queda_enviada_sin_acuse` |
| Escritura en Amazon (`PATCH merge`) | por SKU y por clic | timeout, red o 5xx: `enviada_sin_acuse`, sin reintento. 401 y 429: un reintento de la puerta; si sigue, `rechazada`. 403 y otros 4xx: `rechazada`. 200 sin `ACCEPTED`: `rechazada` | escritor o credenciales que fallan: igual que arriba | «Aplicar» con modo de fila distinto de `live` no sale a la red; la reversa pasa por su permiso en `off` | `test_promociones01_p7_escritura.py`: 200, `INVALID`, 5xx, salir en `off` |
| Lecturas previas al clic (observación, Listings, referencia, modo) | por oferta; el modo por plataforma | sin fila u oferta desconocida: 404 o 422 como hoy, sin insertar | una lectura que falla sube antes de la transacción: no hay fila ni HTTP. Modo ausente o basura: `off` | el modo se relee en cada clic | pruebas de rango, tope, 36 h y modo apagado (P6, P7, `promociones02_a1`, `a2`) |
| Alta en `promo_accion` (`registra`) | una transacción por clic; la oferta es la clave de los índices únicos | error de base: rollback y sin HTTP. Choque de índice: `AccionDuplicada`. `CHECK` del `INSERT`: error real, no 409 | sin base no hay clic | reinicio antes del commit: no hay fila. Después: `pendiente`, 409 durante 5 min y luego huérfana | `test_crea_aplicar_y_salir_son_durables_sin_autocommit`, `test_doble_clic_lo_rechaza_el_indice`, `test_promociones02_a4_huerfanas.py` |
| Sello del acuse (`sella`) | una transacción por fila | si falla, queda `pendiente` y vence; la lectura siguiente no la juzga. El HTTP no se repite | lectura cerró la fila: `False`, aviso y no supera la contraria | reinicio entre HTTP y sello: huérfana a los 5 min; el índice impide un doble clic mientras tanto | `test_sello_sobre_huerfana_no_supera` |
| Cierre (`cierra_por_corrida`) | **por oferta** (sección 2); la corrida es por plataforma | corrida inexistente o no `ok`: no toca nada. Sin observación (MeLi) o sin lectura fresca (Amazon): no juzga. Permiso negado o conexión caída: sube, lo confirmado queda | ingesta apagada o fallida: no hay cierre, las acciones esperan. El fallo del cierre no tumba la ingesta | reinicio a la mitad o segundo cierre simultáneo: la guarda lo vuelve inocuo y la siguiente lectura sigue. Sin corte por día. Cambiar el modo no afecta el cierre | nueva `test_promociones03_cierre.py` por `ingesta_promos` de las dos plataformas, más `p6_cierre` y `p7_cierre` |
| Llamadores e imports | por módulo | un import roto falla al cargar y lo detienen pruebas y `checklist.sh` | `libro` es hoja: sin ciclos ni imports dentro de funciones | el reinicio del contenedor carga el código completo | candados nuevos de la sección 5 |

**Residual P2 (anotado, no frena):** un error de lectura que solo afecte a una oferta detendría las que van detrás en cada corrida. No se conoce un caso; el aviso `el cierre por observacion fallo` queda en el log.

## 5. PR, pruebas, despliegue y comprobación

**Un PR de código.** Toca `libro.py` (nuevo), `acciones.py`, `acciones_amazon.py`, los comentarios de `amazon_escritura.py` que nombran `_prepara_oferta` y pruebas.

**Rojo antes, verde después** (las dos salidas van en el PR):
1. `test_promociones03_cierre.py`: el caso de la sonda por `ingesta_promos`, en `meli` y `amazon_mx`, con la superación inyectada desde otra conexión. Hoy falla en las dos (A/huérfana en Amazon, C en MeLi).
2. `test_architecture.py`: ningún módulo de `app/promos/` importa un nombre `_privado` de otro (hoy falla), y solo `libro.py` escribe `promo_accion` (hoy falla).

**Pruebas existentes:** pasan sin cambiar lo que esperan. Línea base sobre `17158e23` (`65a667d0` solo agrega documentación): `tests/test_promociones*.py`, `test_api_promos_write.py` y `test_arq_precio_m.py`, **301 pasan** (7 min 21 s). Se suman `test_architecture`, `ruff check`, `ruff format --check` y CI en verde.

**Paridad:** arnés temporal, sin commitear, que corre los mismos escenarios (alta, envío y cierre, las tres plataformas) en el árbol base y en el nuevo, con transporte falso, y compara filas de `promo_accion`, dicts devueltos, excepciones con su texto y cada petición HTTP (método, URL y cuerpo). Las únicas diferencias admitidas son las tres de la tabla de la sección 3.

**Red simulada:** las pruebas y el arnés inyectan cliente o `httpx.MockTransport` y no usan credenciales. Nadie pulsa «Aplicar» ni «Salir» ni llama `/api/promos/*` en producción.

**Despliegue:** solo 2.3, tras la auditoría del conjunto: `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh` (`docs/DEPLOY.md`). Vuelta atrás: desplegar el commit anterior; el esquema y las filas no cambian.

**Comprobación en producción, solo lectura:**
1. Antes y después: capturar `/promociones` y contar `promo_accion` por plataforma y estado. Cada diferencia se explica por datos que cambiaron.
2. Tras desplegar, importar los tres módulos dentro de `orbit-app-1` y revisar que la siguiente corrida de cada `promos_*` quede `ok` y sin `el cierre por observacion fallo` en su log.
3. Con `promo_accion` vacía no habrá caso vivo de alta ni de cierre. El reporte lo dice así; queda probado solo por las pruebas.

## 6. Revisión independiente

Revisor: Claude Opus (`claude-code / opus`).

**Ronda 1** (sobre `7b72e0b2138ba5b4fd5aa416457e9f3b44561975`, corrida `48ce9c9d-3fb2-44dc-b3f7-a273ea1aa538`): **Aprobado, sin cambios requeridos** (0 P0/P1 abiertos). Confirmó el cierre por oferta con guarda de estado, la durabilidad de `tx_durable`, la matriz de fallos contra ambos clientes de escritura y la ausencia de ciclos con `libro.py` como hoja.

**Sugerencias opcionales para el PR de código (no bloquean):**
1. Mover `MARGEN_CIERRE` y `PLATAFORMAS_AMAZON` a `libro.py` u otra hoja para evitar ciclos.
2. Declarar los atributos de `Acuse` como propiedades de solo lectura.
3. Actualizar los docstrings que presentan a `acciones.py` como dueño del protocolo.

**Nota operativa:** a la sesión de Opus en Windows se le rechazó el permiso en `gh api` / `ao review submit`; el veredicto se tomó textual de su salida.
