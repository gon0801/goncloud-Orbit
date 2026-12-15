# ADS MOTOR FIXES 01 — decisiones correctas y replay compatible

## 0. Estado y objetivo

Este es un plan para una entrega posterior. **No hay implementación, activación, despliegue ni encargo lanzado.** El primer paso posterior es un PR de plan, revisado por un modelo fuerte distinto al implementador. Los cambios de riesgo empiezan solo con coordinador.

Objetivo: corregir seis hallazgos del motor Amazon Ads sin cambiar umbrales, moneda, ventanas, madurez, TX1/TX2/TX3, claim, apply ni la interpretación de decisiones históricas.

Decisión del dueño: `proteccion_venta_v2` **no pausa por umbral mientras la fuente reciente sea desconocida y no sepamos si hubo venta reciente**. No se añade timeout: el gasto puede continuar hasta que la fuente se recupere o el operador seleccione v1/off. La pausa económica conserva precedencia y las pujas siguen evaluándose.

No se actualiza `plans/manifest.json`: el plan activo actual sigue siendo `arreglos-05`. El coordinador decidirá cuándo registrar esta entrega.

### Restricciones selladas

- `Decimal`, `(valor, moneda)`, escalas congeladas, ventanas, madurez, umbrales y clamps intactos.
- `None` significa desconocido; nunca se sustituye por cero, uno, infinito o el timestamp de otra hoja.
- Replay de revisiones 0/1 y de `proteccion_venta_v1` conserva veredicto y serialización.
- Episodios y decisiones permanecen append-only. No hay backfill, UPDATE ni DELETE.
- No se necesita ninguna migración: `proteccion_venta_reciente.version` ya es `TEXT` y forma parte de su unicidad.
- `apply_harvest` conserva LIST, adopción, reconciliación y anti-duplicado externo.
- La estructura se simplifica después de los fixes, nunca en el mismo PR que un cambio de comportamiento.
- Toda regresión demuestra primero un fallo real contra el código anterior; luego pasa con el fix.

## 1. Dos formas arquitectónicas evaluadas

### Forma A — Costuras locales versionadas y fases posteriores (elegida)

Se conservan los entrypoints actuales y cada estado tiene un solo dueño:

```text
settings -> version de proteccion -> cache/lecturas -> CasoHoja -> politica pura
                                                         |
TX2: recorrido -> reservas de harvest -> pendientes ----+
                     |
TX3: decisiones + transiciones append-only -> apply/revalidacion con version vigente
```

- `CasoHoja.revision` gobierna la nueva guarda R16.
- Una reserva en memoria de TX2 serializa harvest entre ad groups; `decide_hygiene` sigue puro.
- `LecturasPlataforma` conserva los sellos por hoja; `CasoHoja` no cambia de forma.
- `InsumosProteccion.version` selecciona la política y viaja por settings, cache, freeze, episodios y cola.
- La simplificación estructural extrae persistencia, contextos y fases de una hoja en PRs separados con goldens idénticos.

Se elige porque permite PRs pequeños, reversas que conservan replay y pruebas en las entradas reales ya existentes.

### Forma B — `PlanCiclo` inmutable de dos pasadas (rechazada)

Crear un snapshot completo, decidir todo en memoria, deduplicar el plan y persistirlo al final:

```python
@dataclass(frozen=True)
class PlanCiclo:
    casos: tuple[CasoHoja, ...]
    terminos: tuple[ResultadoTermino, ...]
    pendientes: tuple[_Pendiente, ...]

def decide_ciclo(entrada: EntradaCiclo) -> PlanCiclo: ...
def persiste_plan(conn: psycopg.Connection, plan: PlanCiclo) -> list[int]: ...
```

Es atractiva para deduplicar globalmente, pero obliga a rehacer gates, sombras, notas, protecciones, reanudación y orden transaccional antes del primer fix. Mezclaría comportamiento, replay y refactor en un big-bang. Se rechaza para esta entrega.

## 2. Diseño por arreglo

### 2.1 R16/R18: razón de tráfico desconocida no autoriza repetir

**Dueño:** `app/optimizer/politica.py`. Marcador: `app/optimizer/caso.py` y su estampa existente en `app/lecturas_caso.py`.

```python
REVISION_POLITICA = 2

def decide(caso: CasoHoja) -> Veredicto: ...
def EfectoCambio.razon_trafico(self) -> Decimal | None: ...
def reproduce(inputs: dict) -> tuple[str | None, Decimal | None, str | None]: ...
```

Dentro de `_freno_trayectoria`, después de `economia_cambio.juicio_repeticion`:

1. `frena` conserva su `Mantener`.
2. `permite` conserva precedencia R16b y deja pasar el movimiento aunque la razón sea `None`.
3. En los demás veredictos, conservar la guarda de impresiones ausentes y calcular la razón una vez.
4. Si `caso.revision >= 2 and razon is None`, devolver `Mantener(MOTIVO_DATO_FALTANTE)`.
5. Solo si la razón existe, aplicar los umbrales actuales. Revisiones 0/1 conservan el fall-through histórico.

No se cambia `razon_trafico`, R1/R2, R14/R15, R16b ni `_paso`.

**Pruebas de aceptación:**

- Caso reproducido de −25 % con `revision=2`, dirección repetida, clics suficientes y `impresiones_pre7=0`: antes `Mover`; después `Mantener("dato_faltante")`.
- Parametrizar recorte/subida y `(pre_impr=0, dias>0)` / `(pre_impr>0, dias_post_trafico=0)`.
- Revisiones 0 y 1 conservan el `Mover` histórico.
- Un episodio económico real `permite` sigue repitiendo con razón `None`; `frena` conserva su motivo.
- `lee_plataforma(...).caso(...)` nace con revisión 2, sobrevive roundtrip y redecide igual.
- `reproduce` de fixtures 0/1 y de decisiones nuevas conserva `(kind,new_value,currency)`.

**Reversa válida:** volver a emitir revisión 1 conservando la rama 2 para replay. Revertir la rama 2 después de emitir decisiones nuevas no es una reversa válida.

### 2.2 Harvest: reserva por campaña destino y texto dentro de TX2

**Dueño:** una instancia de `ReservasHarvest` creada por `_recorre_plataforma` para una TX2. `_procesa_grupo` reserva antes de anexar `_Pendiente`. `decide_hygiene` no recibe estado mutable.

```python
@dataclass(frozen=True, order=True)
class ClaveHarvest:
    campaign_destino: str
    texto_normalizado: str

class ReservasHarvest:
    def textos(self, campaign_destino: str) -> frozenset[str]: ...
    def reserva(self, clave: ClaveHarvest) -> None: ...
```

Flujo:

1. `_recorre_plataforma` crea la reserva dentro de TX2.
2. Después de resolver `config_harvest`, pasa a `decide_hygiene` la unión de `keywords_existentes` y `reservas_harvest.textos(config.campaign_id)`.
3. Cada `kind == "harvest"` reserva `(campaign_id, normaliza_texto(search_term))` antes de anexar el pendiente.
4. `reserva` es postcondición: si la clave ya existía, falla ruidosamente; la unión previa debió devolver `harvest_duplicado`.
5. Negativos no reservan. Dos destinos distintos pueden cosechar el mismo texto. El orden actual `ORDER BY ag.id` decide el ganador.

La memoria desaparece con TX2. No hay tabla, lock ni migración. Claim, TX3 y `resume_of` conservan la serialización; apply conserva la defensa externa.

**Pruebas de aceptación:**

- Dos ad groups con `" Yoga Mat "`/`"yoga mat"` y mismo destino: antes dos decisiones; después una y `skips.termino.harvest_duplicado == 1`. Gana el menor `ad_group_id`.
- Mismo texto hacia dos destinos: dos decisiones permitidas. Negative no consume reserva.
- Keyword ya existente: cero. Duplicado intra-llamada: comportamiento actual intacto.
- Dos orígenes rivales: solo el ganador del claim decide; no nace otro lock.
- Fallo antes de TX3: rollback sin filas ni reserva durable; reintento reproduce un solo ganador.
- Restart después de TX3: `atender_plataforma` abre `resume_of`, no otra decisión.
- `apply_harvest` sigue adoptando/reconciliando keyword preexistente.

**Reversa:** retirar unión y reserva; no hay datos de reserva que limpiar ni decisiones históricas que reescribir.

### 2.3 Auditoría: `observed_at` de la hoja y de la consulta realmente usada

**Dueño:** `app/lecturas_caso.py` (mapa y resolución del sello) y `app/cycle_recorrido.py` (`_SQL_DECISORAS` expone el `s.synced_at` propio de la hoja para la entrada estacional). Se reemplaza `_observado_al` global por un mapa privado:

```python
def _observado_por_hoja(
    filas_tramos: Sequence[tuple],
    filas_precio: Sequence[tuple],
    filas_tramos_cerca: Sequence[tuple] | None,
    cercas: Mapping[int, dt.date],
) -> dict[int, dt.datetime]: ...

@dataclass(frozen=True)
class LecturasPlataforma:
    _observado_por_hoja: dict[int, dt.datetime]
```

Reglas:

- Sin cerca: máximo de los sellos propios en `filas_tramos` y `filas_precio`.
- Con cerca: descartar el sello base de esa hoja y usar solo `filas_tramos_cerca` más precio/inmaduros.
- Ignorar `None`, otras hojas, roll-ups y eventos de campaña. Sin sello métrico propio, `.get(hoja_id)` devuelve `None`.
- `CasoHoja.observado_al` usa el mapa. `pendiente_bid` y `_sello_bitemporal` conservan `min(decided_at, observado)`.
- Pausa, negative y harvest conservan sus sellos específicos.
- Excepción sellada para todo movimiento estacional emitible sin filas métricas propias en la ventana (la hoja puede estar inerte y `_procesa_decisora` la admite por `tiene_pendiente_t`; `accion_rte_pendiente` o el regreso de `decide` lo calculan con el bid y el destino sin exigir métricas). El mapa no aporta sello y nunca se toma el máximo global. La fuente propia es una por movimiento:
  - `EntradaPendiente` (`entra_temporada_baja`): `ad_entity_state.synced_at` de la propia hoja (`s.synced_at`), la observación de su `current_bid` y su `status` que sustenta la entrada; `_SQL_DECISORAS` la expone y `LecturasPlataforma.caso` la usa si el mapa no trae sello. Es NOT NULL en cuanto existe fila de estado con bid; si llegara `None`, no se inventa sello.
  - `AjustePendiente` (`ajusta_temporada_baja`, tanto el recorte por `Mover` como el `Regresar` por reducción editada) y `RestauracionPendiente` (`sale_temporada_baja`, con presupuesto no topado): `ReduccionVigente.ultimo_el` de la propia hoja, el último cambio de temporada confirmado que dejó la reducción vigente (`confirmado_el` de `v_cambio_bid`, ya congelado en `CasoHoja.historia`). Ambos pendientes solo nacen cuando `reduccion` existe; si faltara, no se inventa sello y se conserva `None` fail-closed.
  - `pendiente_bid` y `_sello_bitemporal` aplican `min(decided_at, observado)` a esa fuente propia. La procedencia nunca se toma de otra hoja ni de un roll-up.

`decision.data_observed_at` es `NOT NULL` (`migrations/0001_initial.sql:855`). No se relaja ni se rellena con un máximo global. Las reglas actuales abstienen una hoja sin evidencia para bid; una esquina inesperada que intente insertar un bid sin sello aborta TX3 atómicamente. Los movimientos estacionales planeados no son esa esquina: tienen sello propio por la observación indicada y no arrastran las decisiones de las demás hojas.

**Pruebas de aceptación:**

- Dos hojas A/B con sellos distintos: antes ambos reciben el de B; después cada una recibe el suyo.
- Una hoja sin sello propio queda `None` y `Mantener`, nunca toma el de su vecina.
- Temporada con fila base más reciente que la cercana: solo se usa la cercana más precio; roll-ups intactos.
- `corre_ciclo` persiste el sello correcto y conserva el clamp futuro.
- `corre_ciclo` live en tres escenarios de temporada (uno por movimiento, porque la fase de la estación los separa): apertura de baja con hoja inerte en `EntradaPendiente`, cambio de reducción en baja con hoja inerte en `AjustePendiente`, y salida de baja con hoja inerte en `RestauracionPendiente`. En cada escenario la hoja estacional no tiene filas propias en tramos ni precio y comparte la TX3 con otra hoja B con métricas propias y una decisión válida (`status='done'`, ambas decisiones persistidas). La entrada emite `entra_temporada_baja` con `data_observed_at = min(decided_at, s.synced_at)`; ajuste emite `ajusta_temporada_baja` y restauración `sale_temporada_baja`, ambos con `data_observed_at = min(decided_at, ReduccionVigente.ultimo_el)`; B conserva su sello propio, la estacional no toma el de B y nada revierte por `NOT NULL`. Replay de cada hoja estacional reproduce `inputs.caso.observado_al` y el mismo veredicto.
- Un intento inesperado de materializar bid sin sello falla TX3 completa, sin fallback.
- `reproduce` histórico no consulta el mapa.

**Reversa:** retirar el mapa y volver a la lectura anterior; no se reescriben decisiones.

### 2.4 Protección `proteccion_venta_v2`

Se separan **soporte puro/codec** y **activación/cableado** para que una reversa conserve la capacidad de leer inputs v2.

#### A. Soporte puro y codec

```python
VersionProteccion = Literal["proteccion_venta_v1", "proteccion_venta_v2"]
VERSION_PROTECCION_VENTA = "proteccion_venta_v1"
VERSION_PROTECCION_VENTA_V2 = "proteccion_venta_v2"
VERSIONES_PROTECCION_VENTA = (
    VERSION_PROTECCION_VENTA,
    VERSION_PROTECCION_VENTA_V2,
)
```

- `_LITERALES_CAMPO[(InsumosProteccion, "version")]` admite exactamente ambas.
- `evalua` valida y despacha por versión. `_evalua_v1` conserva el cuerpo actual y sus goldens.
- Los resultados propagan la versión evaluada; una desconocida falla.
- V2 diverge cuando no hay ancla reciente y `(not cubierta or pedidos is None)`, tanto si no hay episodio como si el episodio ya venció. Devuelve `ResultadoProteccion(version=v2, accion="indeterminada", motivo="venta_reciente_indeterminada", abre_episodio=False)`, conservando `ancla=None, vence_el=None` si no hay episodio o el ancla/vencimiento del episodio vencido si existe. Así un vencimiento no reintroduce una pausa con fuente desconocida.
- Con cero completo, v2 aplica pausa. Con ancla conocida, espera y abre episodio. Un episodio activo conserva su espera; madurez, apertura y `frena_subidas` no cambian. Un episodio vencido con fuente desconocida queda indeterminado y no abre otro.
- `_decide_pause` no se toca: ya suprime la pausa por umbral para `indeterminada` y evalúa antes la económica.

Pruebas: v1/v2 con fuente incompleta y venenosa, cero completo, ancla conocida, episodio activo, episodio vencido con fuente desconocida que sigue indeterminado sin pausa/PUT/cuota ni otro episodio, pausa económica, roundtrip, versión desconocida y replay v1/v2.

#### B. Selección, cache, episodios, cola y CLI

Un solo lector sustituye la fuente booleana en todos los llamadores; después se retira el booleano para evitar contratos divergentes:

```python
def version_desde_settings(settings: Mapping) -> VersionProteccion | None: ...

@dataclass(frozen=True)
class CacheProteccion:
    version: VersionProteccion
    # campos actuales

@dataclass(frozen=True)
class TransicionProteccion:
    version: VersionProteccion
    # campos actuales

def lee_cache(conn, platform, ahora, *, version: VersionProteccion) -> CacheProteccion: ...

def libera_vencidos(
    conn,
    platform,
    *,
    ahora,
    aplicador,
    cycle_id=None,
    proteccion_version: VersionProteccion | None = None,
) -> ResultadoLiberacion: ...
```

- Ausencia devuelve `None`; v1/v2 devuelven su literal; otro valor levanta `ValueError` antes de decidir o aplicar.
- `version` es obligatoria en `lee_cache`, sin default. `insumos`, `transicion` e `inserta_transiciones` usan esa versión.
- `_SQL_EPISODIOS` selecciona solo esa versión. `ON CONFLICT (platform,ad_entity_id,version,ancla) DO NOTHING` queda igual.
- Episodios v1/v2 son historiales independientes. No se hereda una gracia al cambiar de política ni se mezclan versiones al leer. Al volver a v1 se recupera su historial.
- `cli_productos --proteccion` ofrece v1/v2/off. `config_write` valida la resultante con el mismo lector. `off` conserva el descarte atómico actual.
- `_corre_fases` resuelve la versión una vez desde el settings del intento y la pasa a lecturas y apply. Revalidación usa la versión vigente; replay usa la congelada.
- `proteccion_version is None` conserva el apagado. No se mantiene `proteccion_activa: bool` como segunda fuente.

**Pausas `released`:** la puerta actual de `cycle_recorrido.py:202-204` no puede exigir episodio/ancla en v2, porque una fuente desconocida no tiene ninguno. Se introduce una decisión explícita:

```python
def permite_reevaluacion_released(self, hoja_id: int) -> bool:
    if self.version == VERSION_PROTECCION_VENTA_V2:
        return True
    # v1 conserva exactamente la puerta actual
```

En v2, toda pausa `released` se reevalúa con su ventana completa. Si hay cero medido, decide vuelve a pausar sin duplicar fila; si es desconocido, no nace otra pausa y una puja elegible sigue su camino. En cola, `decide_pause` devuelve espera por protección sin PUT ni cuota y la fila queda `released`.

**Pruebas de aceptación:**

- Settings ausente/v1/v2/inválido; CLI escribe v2 y `off` conserva descarte/rollback.
- Cache selecciona solo su versión; inserts repetidos son idempotentes y triggers append-only siguen rechazando UPDATE/DELETE.
- Ciclo shadow con fuente desconocida: no pausa ni episodio nuevo. Cero completo: pausa. Venta conocida: episodio v2.
- Pausa `released` + v2 + fuente desconocida: reevaluación, cero pausas nuevas, puja elegible normal; cola devuelve `espera_proteccion`, `aplicadas=0`, cuota cero y transporte sin PUT.
- Dos barridos consecutivos: mismo estado, sin episodio inventado ni cuota.
- Pausa económica calificada se aplica y cobra como antes.
- Cambio v1→v2→off demuestra aislamiento; replay de cada era se mantiene.

**Activación:** no es automática con el despliegue. Después de replay y aceptación, el coordinador selecciona v2 explícitamente mediante `cli_productos.corre` para MX y US, sin otro cambio de configuración.

**Reversa:** seleccionar v1 u off, revertir solo el cableado y conservar soporte/codec v2 mientras existan decisiones v2. Revertir ese soporte haría ilegibles los inputs congelados y no es una reversa válida.

### 2.5 Calendario del test de temporada

**Ya integrado en la base** (`tests/test_temporada01_a.py:374-378`, commit `5e6c974c`): el test ya parte de doce meses `"normal"`, marca `hoy.month - 1` como `"baja"` y usa `dt.datetime.now(dt.UTC)`. No queda defecto que corregir ni rojo reproducible por esta causa; no se toca el test, no se congela reloj, no se agrega dependencia y no se toca producto.

El test queda como control verde del invariante de doce meses (sin exigir un rojo imposible):

```python
hoy = dt.datetime.now(dt.UTC)
meses_baja_hoy = ["normal"] * 12
meses_baja_hoy[hoy.month - 1] = "baja"
assert meses_baja_hoy.count("baja") == 1
assert meses_baja_hoy[hoy.month - 1] == "baja"
```

## 3. Simplificación estructural posterior

Empieza solo después de integrar los fixes. Cada fase conserva `corre_ciclo`, `atender_plataforma`, TX, claim, apply, orden, notas y replay. Los llamadores privados se migran en el mismo PR; no se mantienen dos firmas privadas paralelas. Reexportaciones solo para consumidores públicos reales y se retiran al completar la migración.

### E1 — Persistencia cohesiva

Crear `app/cycle_persistencia.py` para envelope, decisiones, targets, reactivaciones y sello TX3, moviendo SQL y helpers existentes sin reescribir su semántica:

```python
def _inserta_decisiones(
    conn,
    cycle_id,
    config_version_id,
    decided_at,
    pendientes,
    ids_evaluacion=None,
) -> list[int]: ...

def _compromete_tx3(..., job_key: str, owner: str) -> None: ...
```

`cycle.py` sigue decidiendo cuándo abrir/cerrar cada transacción. Si queda en 900 líneas o menos, se eliminan sus entradas de allowlist; no se sube el techo.

### E2 — Contexto del recorrido

Separar `app/cycle_hoja.py` para el pipeline de una hoja. Contexto inmutable por plataforma y una única salida mutable:

```python
@dataclass(frozen=True)
class ContextoHoja:
    platform: str
    setting_target: Decimal | None
    goals: tuple[g.Goal | None, dict[int, g.Goal]]
    modo: str
    decided_at: dt.datetime
    # snapshots y opciones resueltas una vez

@dataclass
class SalidaRecorrido:
    contadores: _Contadores
    pendientes: list[_Pendiente]
    reservas_harvest: ReservasHarvest
    corte_pause_por_grupo: dict[int, windows.EvidenciaAdGroup | None]
    tick: Callable[[], None]

def _procesa_decisora(conn, *, fila, contexto, salida) -> None: ...
```

No se copian contadores a otro estado. No se paralelizan filas ni se cambia aislamiento.

### E3 — Etapas del pipeline de una hoja

Separar transiciones reales sin cambiar la firma pública anterior:

```python
def _prepara_hoja(conn, fila, contexto, salida) -> PreparacionHoja | None: ...
def _evalua_hoja(conn, preparacion, contexto, salida) -> EvaluacionHoja: ...
def _concreta_hoja(conn, evaluacion, contexto, salida) -> None: ...
```

- Preparar: gates, temporada, inertes, target, sombra, pausa y caso.
- Evaluar: decisor real, comparación de sombra y protección; sin serializar ni Amazon.
- Concretar: gates posteriores, cooldown, freeze y anexo del único pendiente.

**Goldens por fase:** decisiones ordenadas, `inputs`, sellos, notas, episodios, estados del envelope, cola/ledger, llamadas fake y `reproduce`. Corpus: shadow completo, live fake, temporada con cerca, harvest duplicado, v1/v2 y `resume_of`. Solo se normalizan IDs autogenerados y rutas de base efímera; nunca montos, motivos, sellos ni orden. Una diferencia detiene la fase.

## 4. Secuencia de PRs y aceptación

Todos los PRs de código nuevo empiezan con pruebas rojas en base y terminan verdes. El PR 01 es la excepción: su corrección ya está integrada en la base (`5e6c974c`), no aporta código y se verifica como control verde sin rojo exigible. Independiente significa que no necesita otro comportamiento; el orden evita conflictos y mantiene reversas pequeñas.

| PR | Contenido | Depende de | Acepta |
|---|---|---|---|
| 00 | Este plan y prototipos | Aprobación de David | Revisión independiente del plan sin P0/P1 abierto; no código |
| 01 | Calendario dinámico — ya integrado en la base (`5e6c974c`); sin código | — | Control verde: `pytest tests/test_temporada01_a.py::test_temporada01_a_estado_de_baja_con_mantener_pausada`; invariante de 12 meses y `hoy.month - 1`; no exige rojo |
| 02 | R16 + `REVISION_POLITICA=2` | 00 | `pytest tests/test_optimizer_politica.py tests/test_orbit07_m5m6.py tests/test_optimizer_caso.py`; replay 0/1 y R16b |
| 03 | Sellos por hoja/cerca | 00 | `pytest tests/test_lecturas_caso.py tests/test_temporada01_d.py tests/test_cycle.py`; sello persistido y NOT NULL fail-closed |
| 04 | Reserva TX2 harvest | 00 | `pytest tests/test_cycle.py tests/test_optimizer_hygiene.py tests/test_apply_harvest.py`; dos grupos, claim, rollback y resume |
| 05 | Protección v2 pura + codec | 00 | `pytest tests/test_optimizer_proteccion.py tests/test_optimizer_caso.py`; v1/v2, económica y replay |
| 06 | Selección/cache/episodios/cola/CLI v2 | 05 | `pytest tests/test_orbit07_m1.py tests/test_apply_cola.py tests/test_settings_escritura.py tests/test_despliegue_motor.py`; `released`, dos barridos, off e idempotencia |
| 07 | E1 persistencia | 02–06 integrados (01 ya en base) | Goldens idénticos + `pytest tests/test_architecture.py tests/test_cycle.py tests/test_arreglos05_a_ciclo.py` |
| 08 | E2 contexto | 07 | Mismos goldens; llamadores migrados sin doble firma |
| 09 | E3 etapas | 08 | Mismos goldens, replay, resume y allowlist solo retirada si el candado lo confirma |

PRs 02–05 pueden prepararse en paralelo después de 00 (el PR 01 ya está en base y solo se controla en verde), pero se integran de a uno y se vuelve a comprobar cada objetivo sobre la base actualizada. Ninguno incluye refactor.

## 5. Protocolo común rojo-verde

1. Añadir la regresión contra el código anterior y ejecutar el nodo exacto. Guardar salida roja con la diferencia esperada. Un error de colección, fixture o Postgres apagado no cuenta.
2. Aplicar el cambio mínimo y ejecutar el mismo nodo hasta verde. Los controles históricos pasan antes y después; no se reescribe una expectativa histórica para acomodar el fix.
3. Ejecutar la entrada real: `decide`, `reproduce`, `lee_plataforma`/`caso`, `corre_ciclo`, `atender_plataforma`, `lee_cache`, `apply_cola.libera_vencidos` y `cli_productos.corre` según el cambio.
4. Bases PostgreSQL desechables reales para persistencia. Un `skip` no cuenta como aceptación DB. Amazon se sustituye por aplicador/handler falso; shadow afirma cero HTTP y live de prueba solo payloads/readbacks.
5. Las caracterizaciones estructurales no son regresiones: deben pasar en la base y seguir idénticas en cada fase. El retiro de allowlist sí demuestra rojo antes y verde después.
6. Revisar docstrings de la regla tocada, `git diff --check`, diff completo y archivos nuevos antes de cerrar cada PR.

## 6. Matriz de fallos

| Frontera y nivel | Condición | Conducta exigida | Prueba |
|---|---|---|---|
| R16, hoja/candidato | Base cero, sin días o impresiones `None` | Revisión 2: Mantener dato faltante; 0/1 replayan; R16b `permite` conserva precedencia | `decide` con dos geometrías y R16b |
| Replay, fila congelada | Revisión ausente/0/1 o protección v1 | Misma decisión, sin releer DB ni usar settings vigentes | Literales y `reproduce` golden |
| Ingesta reciente, plataforma/día | Timeout, 429 o 5xx | Reintentar transitorio por mecanismos actuales. Si cobertura queda incompleta, v2 no pausa por umbral; no marca venta cero/perdida ni crea timeout | Días faltantes, `evalua`, ciclo y cola |
| Ingesta reciente | 401/403 | Detener ingesta/ciclo según guarda existente; no autorizar pausa por ausencia ni marcar datos perdidos | Permiso falso; ciclo failed y cero decisiones nuevas |
| Respuesta reciente | Vacío con cobertura completa vs. incompleta | Completo es cero medido y permite pausa; incompleto es desconocido y v2 no pausa | Dos estados en `evalua` y `lee_cache` |
| Métrica reciente por hoja | Día venenoso pero ancla conocida | La venta conocida manda: espera y abre episodio; otro dato malo no borra ancla | `lee_cache` y casos A-H existentes |
| Episodio vencido, hoja/cola | Fuente reciente desconocida y sin ancla reciente | V2 conserva indeterminada con ancla/vencimiento originales; ninguna pausa nueva, PUT, cuota ni otro episodio; no es un timeout de corte | Regresión en `evalua`, ciclo y dos barridos de cola |
| Lectura TX2, plataforma | Timeout/conexión/error SQL o vacío inesperado | TX2 revierte, ciclo failed, cero TX3/apply; reserva desaparece; nada se convierte en cero | Fallo inyectado en `lee_plataforma` |
| Permisos DB, ciclo/barrido | SELECT/INSERT denegado | Propagar y detener; no consumir episodios ni marcar datos perdidos | Rol restringido; estado sin cambios |
| Sellos, hoja/consulta | Otra hoja tiene sello mayor; hoja cercada sin fila cercana; hoja con pendiente estacional (`Entrada`, `Ajuste`, `Restauracion`) sin métricas propias | `None` o sello propio; nunca máximo global ni fila base excluida; entrada usa `ad_entity_state.synced_at` y ajuste/restauración `ReduccionVigente.ultimo_el`; no revierte TX3 de otras hojas | Dos hojas y dos variantes de cerca; `corre_ciclo` con entrada, ajuste y restauración inertes junto a otra hoja válida |
| Sello faltante/futuro | Sin sello métrico propio u observación posterior | Sin fallback métrico; futuro se clampea; los movimientos estacionales planeados usan su sello propio; intento de bid sin sello aborta TX3 | `caso`, `pendiente_bid`, `corre_ciclo` |
| Reserva harvest, TX2/campaña/texto | Dos grupos califican al mismo destino | Primero por `ag.id`; segundo skip; negative no bloquea; destino distinto no colisiona | `corre_ciclo` con dos grupos |
| Claim, plataforma | Dos procesos deciden | Un solo origen; el otro ocupado; no otro lock | Dos threads/orígenes |
| TX3, origen | Error insert, lock, claim perdido o restart antes de commit | Rollback atómico de decisiones, targets, reactivaciones y episodios; no apply; siguiente origen reconstruye | Fallo inyectado y `atender_plataforma` |
| Restart después de TX3 | Proceso muere antes/durante apply | `resume_of` completa pendientes sin redecidir, nueva reserva ni nuevo cupo | Goldens y doble barrido |
| Apply harvest, job/identidad | Timeout, 429/500 tras envío | Máquina actual: ledger incierto y conciliación; nunca retry ciego | Transporte falso + siguiente conciliación |
| Apply harvest | 401/403 o identidad inválida | Aborto global sin más mutaciones; reserva TX2 no sustituye defensa externa | Suite apply existente y cero llamadas posteriores |
| Lectura externa harvest | Respuesta vacía/incompleta o keyword preexistente | No crear con lectura insuficiente; adoptar/reconciliar solo por reglas actuales | LIST vacío/incompleto/preexistente |
| Pausa económica, hoja | Fuente reciente desconocida pero economía madura califica | Pausa económica conserva precedencia y cobro actual | `decide_pause` y apply con v2 |
| Config/modo | Ausente, v1, v2, corrupto, off/shadow/live | Ausente=off; v1/v2 explícitos; corrupto falla antes de decidir/aplicar; shadow sin HTTP; off descarta esperas | Settings, CLI y goldens |
| Cambio v1↔v2 durante cola | Episodios de ambas versiones | Revalidación usa vigente; replay usa congelada; historiales separados; no backfill | Cache, cola, replay y secuencia off |
| Cierre del día/reintento | Ya existe origen comprometido | No hay segundo origen salvo `forzar`; plan actual decide resume/no-op | Goldens de plan y resume |
| Refactor, fase | Cualquier diferencia funcional/serialización | No se acepta; revertir extracción, no ajustar goldens | Matriz idéntica E1/E2/E3 |

## 7. Riesgos y reversas operativas

- **R16 reduce movimientos nuevos:** intencional. Volver live a revisión 1 conservando rama 2.
- **Harvest cambia el origen auditado:** gana el primer grupo por id, explícito y determinista. Apply sigue como respaldo.
- **Sellos pueden ser más viejos:** es la procedencia correcta. No se reescribe historia ni se relaja `NOT NULL`.
- **V2 puede dejar gasto corriendo indefinidamente:** riesgo aceptado por el dueño. Salida: v1 u off; no deadline.
- **Episodios separados:** activar v2 no hereda una gracia v1; evalúa evidencia fresca. Volver a v1 recupera su historial. No se copian ni cierran filas.
- **Rollback con setting v2:** el binario viejo no la reconoce y falla cerrado. Primero seleccionar v1/off; después revertir cableado, conservando política/codec v2 para replay.
- **Refactor:** cualquier diferencia de golden, replay, orden, restart o claim detiene la fase. Nunca se sube allowlist para aprobar.

## 8. Definición de terminado del encargo posterior

1. Cada PR incluye salida roja real contra base y verde final de sus pruebas nuevas, con las entradas nombradas.
2. Replay 0/1 y v1 reproduce igual; revisión 2 y v2 sobreviven freeze/codec. Episodios permanecen append-only por versión.
3. `uv run --frozen python -m pytest -q` con PostgreSQL utilizable antes de integrar el conjunto. Un skip DB no cuenta como verificación.
4. `ruff check --fix app tests tools && ruff format app tests tools` y `pre-commit run --all-files` pasan.
5. `graphify update .` después de modificar código y revisión del grafo resultante.
6. Un modelo distinto al implementador audita todo el diff antes de desplegar. P0/P1 siguen la política del repo; P2 queda escrito.
7. Activación v2 solo después de replay y aceptación, por el camino CLI real y coordinado. No se activa por actualizar binarios.
8. `git status` sin logs, DB temporal ni artefactos de prueba no solicitados. Fallos previos se comparan contra base y se anotan, no se arreglan como efecto colateral.

## 9. Prototipos incluidos en este paquete de diseño

`docs/evidencia/ads-motor-fixes-01/prototipo/prototype.py` ejecuta sin red, Amazon ni cambios en el motor:

- R16: comportamiento actual −25 % y propuesta rev1/rev2.
- Reserva harvest: mismo texto/destino deduplicado y otro destino permitido.
- Sellos: máximo global actual frente a sellos por hoja.
- Protección: v1 pausa con fuente desconocida; v2 no pausa; cero medido pausa; ancla espera; económica conserva precedencia.
- Calendario: doce meses.

La salida verificada vive en `docs/evidencia/ads-motor-fixes-01/prototipo/observed.txt`. Es evidencia de la propuesta, no de una implementación futura.
