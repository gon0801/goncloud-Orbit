# APPLY — contrato fino del módulo de escritura (ORBIT 04 / PR2)

> **Propósito:** el motor escribe a Amazon POR PRIMERA VEZ. Este documento es
> la traducción operativa del header de `plans/orbit-04.md` (las 26
> decisiones SELLADAS): cada candado con su cita ("sellado N" = decisión N
> del header), cómo se verifica y qué deja abierto. Las tareas 1.2
> (migración `0002_apply.sql`) y 1.3 (`app/ads/write.py`) lo implementan AL
> PIE DE LA LETRA; las fases 2-4 lo consultan. Si este brief y el header se
> contradicen, **el header manda**: se detiene y se reporta, no se
> "arregla" en código.
>
> Notación: **sellado N** = decisión sellada N del header. **unknown** =
> punto que el header declara abierto (§13). **pendiente** = detalle fino
> que el header deja al implementador de 1.2/1.3 DENTRO de lo sellado; este
> brief no lo resuelve.

## 0. Checklist 1:1 — decisión sellada → sección → verificación

| Sellado | Sección | Candado central | Se verifica en |
|---|---|---|---|
| 1 Híbrido con ventana de veto | §1 | Solo cortes en cola; default al vencer = APLICAR; nada nuevo se cuelga de la cola | tests 2.2 |
| 2 Ventana 48h, reloj no se detiene | §1.4 | `vence_el` + notificación al encolar | tests 2.2, 3.3 |
| 3 Veto durable 30d | §1.4 | `vetoed` con `vence_el` editable al vetar; al vencer se re-propone | tests 2.2, 3.1 |
| 4 `apply_queue`: estados y clave de efecto | §1 | Tabla de transiciones + clave `(platform, ad_entity_id, familia, search_term)` + triggers | DoD 1.2 completo |
| 5 Skip por clave de efecto | §2 | En-vuelo o bloqueo vigente → no se re-decide la clave | tests 2.2 |
| 6 Shadow + flip + re-validación + orden | §2, §3 | Shadow jamás libera; discard masivo en el flip; re-validación PRE-claim; orden claim→quota→ledger→HTTP | tests 2.2 |
| 7 Rampa por config | §5 | Día 1: 10 bids / 2 pauses / 5 negatives / 2 harvests por día y plataforma; unidad = operación lógica; reversas exentas | tests 2.2 (DoD) |
| 8 Quota sellada en schema | §5 | Fila del día solo desde config (trigger); `used` creciente; `quota_date` = día UTC; 429 sin recobro; 5xx no reintenta | DoD 1.2 |
| 9 Cliente de escritura | §8 | Allowlist default-deny; scope del profile de LA plataforma; quantize 2 dec + moneda vs `goal.bid_currency` | DoD 1.3 |
| 10 Ledger `apply_attempt` | §4 | Toda mutación nace pre-HTTP; sello una sola vez (trigger acotado); no existe 4º intento = COUNT | DoD 1.2, tests 2.1 |
| 11 Integración en el ciclo | §9 | Apply DENTRO del lock; heartbeat; guard running; ownership-check pre-HTTP | tests 2.4 |
| 12 Reversas (regla 7) | §7 | Tabla de reversas; en ledger como tipo reversa; exentas; NO limpian cooldown | tests 2.1/2.2/2.3 |
| 13 Harvest + reconciliación viva | §6 | `harvest_job` nace AL LIBERAR; identidad completa; fallo definitivo → reversa + alerta | tests 2.3 |
| 14 Bid del harvest | §6 | Sugerido consultado al aplicar, clampeado, persistido pre-POST; sin sugerencia → default | tests 2.3 |
| 15 Goals de harvest | §11a | Un goal por config; destinos ENABLED; ids POST-sync | seeds 4.2 |
| 16 Cache actualizado CON el readback | §9 | UPDATE acotado de `ad_entity_state` con lo LEÍDO; re-check por GET fresco | DoD 1.2, tests 2.1 |
| 17 Gracia de reactivación 7d | §3.3 | `reactivacion_manual` (`detectada_en`) escrita por el aplicador; gracia desde ahí | tests 2.2 |
| 18 AUTH de escritura | §10 | Token estático (secrets 0600, `register_secret`, `compare_digest`, solo header); `ConexionEscritura` (DSN admin) | tests 3.1 |
| 19 Telegram fail-silent | §10 | Aviso al encolar + digest por ciclo ejecutor + alerta harvest; fallo → NOTA en `notes` | tests 3.3 |
| 20 UI mínima de veto | §10 | Pendientes + vencimiento + vetar con bloqueo editable; auth de 18 | tests 3.1 |
| 21 `applied_count` + cooldown por EJECUTOR | §9 | Cooldown mira `applied_cycle_id` (ciclo que EJECUTÓ) | tests 2.1 |
| 22 `HAY_MODULO_APPLY` | §9 | Se enciende en 2.4 con candado regla 9 (shadow → cero HTTP) | tests 2.4 |
| 23 PROBE de formas reales | §8, §13 | Las 4 formas con reversa/neto-cero; fija shapes de acks; `tools/smoke_apply.py` | tarea 2.5 |
| 24 Deploy endurecido + 0002 | §12 | 0002 con GRANTs positivos completos; aplicada en goncloud (4.1); `test_schema` parsea 0002 | 4.1 |
| 25 Spec deltas | — | CONTEXTO.md + DATABASE.md actualizados por 1.1 | este PR |
| 26 Goals amigables | §10 | CLI + endpoints write (incl. `harvest_*`) con auth; una sola implementación | tests 3.2 |

---

## 1. Máquina de estados de `apply_queue` (0002)

### 1.1 Perímetro (sellado 1)

HÍBRIDO con ventana de veto: **los bids aplican automático en su ciclo** (no
tocan la cola); **los cortes (pause / negative / harvest) van a la cola** con
ventana. Tres candados de perímetro:

- SOLO cortes viven en la cola.
- **Default al vencer la ventana = APLICAR** (el silencio del dueño no
  bloquea; el veto explícito sí).
- **Nada nuevo se cuelga de la cola**: si una superficie futura quiere
  encolar algo, requiere decisión nueva del dueño — no extensión silenciosa.
- **Perímetro ampliado (AUTO-03, S9, David 2026-11-05)**: `pause` sobre la
  entidad `product_ad` es parte de la cola, con kind `pause` (no un kind
  nuevo), familia `entity_cut` y la misma cuota de pausas. La ejecución de
  esa pausa corre en el ciclo (TX4) como `app_decide` sobre el ledger de
  retiro; ver la spec
  `docs/superpowers/specs/2026-10-24-decisiones-producto-design.md`,
  sección «Supuestos de construcción».

### 1.2 Tabla de transiciones EXACTA (sellado 4)

| Estado | Transiciones permitidas |
|---|---|
| `pending_veto` | `vetoed` \| `released` \| `discarded` |
| `released` | `vetoed` \| `applying` \| `discarded` |
| `applying` | `applied` \| `failed` |
| `vetoed` | (terminal) |
| `applied` | (terminal) |
| `failed` | (terminal) |
| `discarded` | (terminal) |

Notas selladas sobre la tabla:

- **`released` SIGUE vetable** (r2 grok: mientras espera quota sigue siendo
  vetable — el 6º negative del lote arras esperando días era invetable).
  SOLO `applying` es punto de no retorno: el veto contra `applying` se
  rechaza ("en vuelo").
- NO existe `applying → discarded`: la máquina no descarta en vuelo (r3
  qwen; ver orden en §3).
- Descartes (`pending_veto/released → discarded`): flip de cutover (§2) y
  re-validación fallida (§3), con nota.
- El discard de una fila **shadow** exige admin POR SCHEMA (candado del
  trigger, como el veto): es la ceremonia del flip de ORBIT 05 (§12) — el
  motor solo descarta filas live (hallazgo post-merge PR #25).

### 1.3 Clave de efecto (sellado 4)

Clave de conflicto: **`(platform, ad_entity_id, familia, search_term)`** con

- `familia = 'entity_cut'` → pause (`search_term` NULL)
- `familia = 'term_cut'` → negative Y harvest (`search_term` NOT NULL)

`kind` (pause/negative/harvest) queda como **dato auditable**, NO en la
clave: con `kind` en la clave, un veto de negative se eludía proponiendo
harvest del MISMO término (r2). Con familia de efecto, negative y harvest
del mismo término **chocan** — consistente con `decision`, que ya los trata
como excluyentes por término (únicos parciales de 0001).

### 1.4 Ventana de 48h y veto durable 30d (sellados 1, 2, 3)

- **Ventana 48h** (`vence_el`): el reloj NO se detiene por infra caída. Si
  Telegram falla al notificar, el fallo deja **NOTA en `notes` del ciclo**
  (visible en Salud) — el silencio del canal jamás es invisible (r2).
  Notificación al ENCOLAR con vencimiento (sellado 19).
- **Veto DURABLE 30d, editable al vetar** (columna `vence_el` de la fila
  `vetoed`, consultable; `vetoed_at`/`vetoed_by` dejan el rastro). Al
  vencer el veto, el motor **re-propone con datos frescos** (nueva decisión,
  nueva fila en cola) — el vencimiento NO reanima la fila vieja.
- **El veto es del EFECTO, no de una fila (ARREGLOS 05 E)**: vetar cualquier
  fila de una clave `(platform, ad_entity_id, familia, search_term)` veta en la
  misma transición TODAS las filas vetables (`pending_veto`/`released`) de esa
  clave con el mismo `vence_el` y actor. Así, con una práctica vencida y un
  corte real conviviendo (0098), vetar la práctica detiene el corte real. Si
  otra fila de la clave ya está `applying` (punto de no retorno), el veto
  responde 409 y no toca nada. El veto toma un candado asesor por clave
  (`hashtextextended`) que el trigger de INSERT de la cola toma igual: una
  decisión ya calculada antes del veto no puede entrar en la cola después de
  confirmado (el trigger ve el veto vigente y levanta `unique_violation`).

### 1.5 Candados de schema (sellado 4)

- **Nace `pending_veto` por trigger de INSERT**: un INSERT directo en
  `released` revienta (saltaría la ventana).
- **Transiciones selladas por trigger de UPDATE**: toda transición fuera de
  la tabla §1.2 revienta. Las transiciones son atómicas en la app:
  `UPDATE … WHERE estado = <estado esperado>`; cero filas afectadas =
  perdió la carrera (releer, no aplicar).
- **Unicidad de efectos live y deduplicación de prácticas vigentes
  (ARREGLOS 05 E, migración 0098)**: el índice único parcial
  `apply_queue_live_efecto_unico` cubre SOLO `modo='live'` no terminal (como
  máximo un efecto live no terminal por clave; `NULLS NOT DISTINCT` es
  obligatorio porque `search_term` es NULL en los pause, sin él dos pauses de
  la misma entidad no chocarían). La deduplicación de prácticas shadow
  vigentes y el bloqueo de un shadow contra un efecto live viven en el trigger
  `apply_queue_clave_vigente`: una shadow no terminal deduplica mientras
  `vence_el > now()` (reloj de la base). Una shadow **vencida** no bloquea el
  SELECT ni el INSERT de la decision real, y conserva su fila e historial; no
  se promociona a live ni se borra. El índice mixto de 0002 se retira. El
  trigger además bloquea el alta cuando hay un `vetoed` vigente
  (`vence_el > now()`) y comparte con el veto un candado asesor por clave, de
  modo que veto y alta de la misma clave se serializan. Verificación contra el
  PG16 del server: unknown (§13).
- **`vetoed` sellado en SCHEMA**: la transición a `vetoed` exige
  `current_user` admin (trigger) — el rol del motor (`app_decide`) NO puede
  vetar, ni siquiera con el UPDATE que necesita para el claim (r2 grok 7:
  el mismo hueco que la ronda 1 cerró para quota). El endpoint de veto
  corre como admin (§10, sellado 18).

### 1.6 Encola la APP; invariante corte↔cola (sellado 4)

- **La APP encola** (INSERT en `apply_queue`), no un trigger sobre
  `decision`: el encolado necesita el **modo efectivo por decisión**
  (escalera + `goal.mode` + `enabled` + existencia) para decidir el
  shadow-mark (§2).
- **Invariante corte↔cola (testeado)**: toda decisión de corte del ciclo
  tiene su fila en la cola O su skip registrado — jamás un corte huérfano
  en `decision` (r2 grok 8). El skip es por clave de efecto con motivo
  `veto_pendiente` (§2).

**Verificación (DoD 1.2):** transición ilegal revienta en las 3 máquinas;
INSERT directo en `released` revienta; `app_decide` no veta (trigger
`current_user`); dos cortes en vuelo de la misma clave de efecto chocan
(incluye pause con `search_term` NULL y negative-vs-harvest del mismo
término); GRANTs probados con el rol real (no superuser).

---

## 2. Shadow y flip; skip por clave de efecto (sellados 5, 6)

### 2.1 Shadow

- En shadow los cortes SÍ se encolan, marcados **`modo='shadow'`** — el
  dueño practica el veto con candidatos reales.
- Una fila shadow **JAMÁS transiciona a `released`**: solo es vetable
  (práctica del veto, con admin) o descartable. Cero HTTP sale de una fila
  shadow (candado regla 9; escalera shadow → cero HTTP).
- **Flip de ORBIT 05**: TODA fila shadow pendiente pasa a `discarded` EN
  BLOQUE (una transacción; conteo antes/después en el checklist §12). El
  live arranca SOLO con decisiones frescas post-flip y su ventana completa
  — sin flush de cortes rancios (r2 codex+grok: era el hueco más caro).

### 2.2 Skip `veto_pendiente` por clave de efecto (sellado 5)

El ciclo no re-decide una clave de efecto cuando existe:

1. **en-vuelo**: una fila LIVE no terminal de esa clave en la cola, o una
   práctica SHADOW no terminal todavía VIGENTE (`vence_el > ahora`, reloj de la
   base). Una práctica shadow **vencida** no bloquea: conserva su historia y
   el motor decide y encola sobre la clave (ARREGLOS 05 E), o
2. **bloqueo vigente**: fila `vetoed` de esa clave con `vence_el` vigente.

Claves distintas avanzan (el bloqueo es por clave de efecto, no por entidad
ni por kind). Un veto VENCIDO no bloquea: al vencer, el motor re-propone
(sellado 3). El skip queda registrado con su motivo — invariante §1.6.

---

## 3. Orden sellado del apply de un corte (sellados 6, 13, 17)

```
1. re-validación sobre la fila released (PRE-claim): gate de ancestros
                          (CAMPANA ACTIVA 01) + regla con evidencia fresca
2. cobro de quota         (una operación lógica; §5) — ANTES del claim: la
                          máquina no tiene applying -> released (0002)
3. claim atómico          released -> applying   (UPDATE ... WHERE estado='released')
4. fila del ledger        apply_attempt ANTES del HTTP (§4)
5. HTTP de mutación       (write client, §8; heartbeat y ownership-check, §9)
6. readback + sello       ack/resultado/finished_at una vez; resumen y
                          applied_cycle_id AL CONFIRMAR (§4); cache con lo
                          LEÍDO (§9)
```

**Un descarte ocurre SIEMPRE antes del claim y NUNCA después del cobro**
(r3 qwen: la quota no se quema en descartes; la máquina no tiene
`applying → discarded`).

### 3.1 Re-validación (PRE-claim, sobre la fila `released`)

Re-evalúa el corte contra la **ventana FRESCA** de datos — jamás reusa los
insumos congelados de la decisión:

- **Gate de ancestros (CAMPAÑA ACTIVA 01)**: campaña o ad group no ENABLED
  en el cache → discard PRE-claim `campana_no_enabled`/`grupo_no_enabled`,
  antes del LIST fresco y del cobro.
- **Regla re-evaluada completa**: PAUSE `orders=0 ∧ clicks≥umbral_corte ∧
  cost≥{us: 40 USD, mx: 500 MXN}` (CORTES 03; antes 12/200); NEGATIVE
  `orders=0 ∧ clicks≥umbral_corte
  ∧ cost≥piso` (pisos adaptativos de CORTES 01). Si ya no califica — el
  término vendió durante las 48h, o el umbral re-resuelto ya no se alcanza
  — pasa a `discarded` CON NOTA. Jamás se corta por silencio contra la
  regla (sellado 6).
- **`umbral_corte` se RE-RESUELVE de CORTES 01** con evidencia FRESCA
  anclada al **reloj de LIBERACIÓN**: `ventanas_evidencia_ad_group(conn,
  platform, decided_at)` se llama con el instante de LIBERAR como
  `decided_at` (no el de decidir) — contrato cross-plan sellado en el spec
  de cortes-01. **Jamás** reusa `inputs.corte.umbral_clicks_usado`
  congelado ni se limita a `orders>0` (el umbral fresco también puede
  descartar).
- **Target de una PAUSE de hoja (AUTO-03 S12)**: goals y margen de
  plataforma se leen frescos; los peldaños por entidad (`margen_familia`,
  `margen_producto`) salen del `inputs.target_snapshot` congelado de la
  decisión. Si la decisión ganó con `margen_producto` y la huella del ad
  group ya no es la congelada (otro producto entró o salió del grupo), la
  fila pasa a `discarded` con `alcance_cambio` antes del claim.
- **Re-check de estado vivo por GET fresco** (jamás el cache, sellado 16):
  además alimenta la detección de reactivación manual (§3.3).

### 3.2 Claim atómico

`UPDATE apply_queue SET estado='applying' WHERE id=:id AND
estado='released'` — cero filas = perdió la carrera (p.ej. un veto que
llegó primero): releer y no aplicar. El veto por EFECTO (ARREGLOS 05 E) veta
todas las filas vetables de la clave en una sola transición: gana o pierde
limpio contra el claim de cualquiera de ellas; si alguna ya está `applying`,
responde 409 "en vuelo" y no toca ninguna.

### 3.3 Reactivación manual y gracia 7d (sellado 17)

El re-check por GET fresco ve la entidad ENABLED con una pausa propia
verificada **posterior a su última detección** → agrega una fila a
`reactivacion_manual (ad_entity_id, detectada_en)` (PK compuesta desde
0113, AUTO-06; **la escribe el APLICADOR, no el sync**; grants INSERT/SELECT
acotados a `app_decide`). **Gracia = 7d desde la detección más reciente**:
durante la gracia el motor no vuelve a cortar esa entidad; al terminar puede
volver a pausarla, y si el dueño la enciende de nuevo nace otra detección. La
pausa que deshizo la temporada no cuenta como propia. `structure.py` no se toca; solo el caso detectable (residual #3
del header declarado).

---

## 4. Ledger `apply_attempt` (0002) y resumen `decision_application` (sellado 10)

### 4.1 Ledger append-only con sello

TODA mutación — bid, corte, reversa, probe — nace como fila del ledger
**ANTES del HTTP** con: `decision_id` (NULL permitido SOLO para probes),
`seq` (número de intento de la decisión), `tipo` (`normal` / `reversa` /
`probe`), **`request_payload`** con la INTENCIÓN lógica (para harvest: el
bid efectivo a escribir, sellado 14; el envelope de contenedor/enum/type-cast
del wire lo aplica `write.py` de forma determinista — los deletes SÍ se
congelan exactos porque su wire es el filtro; declaración post-probe 2.5,
hallazgo reviewer Obs 3), `quota_cobrada`, `started_at`.

El ack/resultado/`finished_at` se sellan **al volver, SOLO una vez**:

- **Trigger acotado por columnas, patrón `sku_cost_solo_cierra_vigencia`**
  (r3 qwen: el append-only estricto de `prohibir_mutacion` bloquearía el
  sello): SOLO ack/resultado/finished_at pasan de NULL a valor, UNA vez;
  cualquier otro UPDATE/DELETE revienta.
- La tabla se declara **excepción deliberada** en los invariantes de
  `tests/test_schema.py` — mismo trato que `decision_application` en 0001.

**"No existe 4º intento" = COUNT verificable**: tope de reintentos por
decisión = 3 (tarea 2.1); un 4º intento revienta contra el COUNT del
ledger.

**Residual declarado (ADV-08, review adversaria de phase 2):** el sello por
decisión (`ok:reconciliado` con `ack` NULL) cierra TODAS las filas sin
sello de la decisión cuando la evidencia viva resuelve el efecto — incluida
la de un intento que murió ANTES de enviar (crash entre ledger-commit y
HTTP): el ledger puede afirmar un intento que jamás salió. El tope-3 las
CUENTA igual (conservador: un intento fantasma consume un hueco del tope,
jamás lo regala). No hay forma barata de distinguir "nunca salió" de
"salió y no se selló" sin leer `started_at` contra el log de acceso — si
ese poder se necesita, es decisión nueva del dueño.

**Evidencia previa al envío (ARREGLOS 05 B, migración `0095`).** La fila nace
además con lo que Orbit leyó en Amazon justo antes de enviar, y eso nunca
cambia (lo sella el disparador, no el permiso): `bid_previo NUMERIC(14,4)`,
el bid de la hoja antes de un PUT de puja (la lectura fresca de TEMPORADA
01 E), y `ausencia_previa JSONB`, la identidad (ad group, texto y match) que
una lectura COMPLETA de lista no encontró viva antes del POST de un
negative. A lo sumo una de las dos por fila; `app_decide` no las actualiza.
Sin lectura concluyente no nace el intento y no sale el envío. Un intento de
creación puede además guardar su ACK antes del sello (`_guarda_ack`): la
cosecha lo hace y verifica ese ID por lectura antes de sellar `ok`.

### 4.2 `decision_application` queda como RESUMEN

- Su PK única (`decision_id`) se respeta: **reintentos = UPDATE del
  resumen** (acks acumulados) **+ fila NUEVA del ledger** (r2 grok 12).
- **`applied_cycle_id` se sella AL CONFIRMAR** (jamás pre-HTTP: un crash no
  cuenta como applied; lo consume el cooldown por ciclo EJECUTOR, §9).
- El resumen sigue siendo la fuente del veredicto para cooldown
  (`verify_ok IS TRUE`), igual que en 0001.

**Verificación (DoD 1.2):** el trigger del ledger deja pasar SOLO el sello
NULL→valor una vez; `test_schema` declara la excepción; COUNT del tope
testeado en 2.1.

### 4.3 El desenlace "no aplicado": `decision_sin_aplicar` (0044, ADS D.1)

Toda decisión aplicable (`bid`/`pause`/`negative`/`harvest`) de un ciclo
**live ya cerrado** tiene exactamente UN desenlace visible:

- **aplicada** → `decision_application` (el resumen de §4.2);
- **no aplicada por el aplicador** → `decision_sin_aplicar`
  (append-only por GRANTs, PK `(decision_id, cycle_id)`: un re-run del mismo
  ciclo ejecutor no duplica; `cycle_id` es el ciclo EJECUTOR, no el decisor);
- **corte con fila terminal en la cola** (`vetoed`/`discarded` con
  `discard_motivo`) → la propia `apply_queue` (no se duplica en la tabla
  nueva).

El motivo es un vocabulario CERRADO (`app.apply.MOTIVOS_SIN_APLICAR`,
espejado por el CHECK de la tabla): `modo_no_live`, `ya_aplicada` (en el
vocabulario pero **jamás escrita**: su desenlace ya es el resumen),
`bid_incompleto`, `entidad_no_decisora`, `tope_intentos`, `fuera_de_cap`,
`fallo_http`, `sin_quota`, `espera_target`, `sin_respuesta`, `perdida`,
`choque_clave` (D.1b). Después se agregaron `espera_proteccion` (0081),
`bid_cambiado_fuera` (0093) y `vigencia_vencida` (0094, §9.1).

**`choque_clave` (D.1b):** la decisión de corte live cuyo INSERT chocó la
clave de efecto en vuelo (otra fila live no terminal o una práctica shadow
vigente con la misma clave; ARREGLOS 05 E). No
deja fila en la cola y, sin registro, `v_decision_huerfana` la listaría
como `huerfana` sin serlo. El registro usa el modo del **envelope**
(`encola_cortes` solo lo escribe en ciclos live; en shadow el desenlace
es la práctica de veto del dueño, sellado 6) y corre FUERA del savepoint
por fila, para que el rollback del INSERT que chocó no se lo lleve. El
CHECK de 0044 nació anónimo; 0045 lo re-crea nombrado
`decision_sin_aplicar_motivo_check` con la lista ampliada (mismo orden
que la constante).

**`perdida` (D.1b):** sigue en el vocabulario y en el CHECK (puede haber
filas históricas) pero `libera_vencidos` ya NO la escribe: el claim del
harvest perdido contra un veto queda como contador del resumen
(`carreras_perdidas`) y su desenlace ya es visible en la fila de la cola
(`vetoed`) — duplicarlo en la tabla no agrega nada.

**Auditoría:** `v_decision_huerfana` lista las decisiones live de ciclos
cerrados SIN ninguno de los tres desenlaces, con `origen` en tres valores
por precedencia: `sin_registro` (ciclo cerrado ANTES de la migración 0044:
hueco histórico conocido), `en_cola` (fila live NO terminal en la cola —
`pending_veto`/`released`/`applying`: la decisión sigue en vuelo, atorada
pero visible, no es un hueco) y `huerfana` (posterior: debió quedar
registrada — auditar una a una). Una decisión con CUALQUIER fila
`modo='shadow'` en `apply_queue` (en cualquier estado) queda fuera de la
vista: su desenlace es la práctica de veto del dueño (sellado 6), no un
apply que debió registrarse.

```sql
SELECT * FROM v_decision_huerfana WHERE origen = 'huerfana';
```

---

## 5. Quota y rampa (sellados 7, 8)

### 5.1 La fila del día nace SOLO desde config (fail-closed)

- **Trigger en `apply_quota_state`**: la fila del día `(motor, quota_date)`
  solo nace con `cap` copiado de la clave mapeada en `config_version`
  vigente. **Sin clave → NO nace fila → cero applies** (fail-closed), y el
  estado "fail-closed activo" es **VISIBLE en Salud** (no se disfraza de
  rampa sana).
- **`used` creciente** (trigger: un UPDATE que decremente `used` revienta —
  en 0001 esto no era enforceable; 0002 lo sella).
- **`quota_date` = día UTC de la base** (`(now() AT TIME ZONE 'UTC')::date`
  en la expresión, no `CURRENT_DATE`: r2 codex — DATE sin zona + sesiones
  con TZ distinta duplicaban el cap).
- **Vocabulario cerrado** en `motor`: `ads_optimizer:<platform>:<kind>` con
  `kind ∈ {bid, pause, negative, harvest}` (los cuatro de la rampa). Un
  `motor` fuera de vocabulario revienta. Kinds nuevos de quota = decisión
  nueva del dueño, no extensión del motor.

### 5.2 Mapeo sellado config ↔ quota (testeado)

| `kind` | Clave en `config_version` | Fila en `apply_quota_state` (`motor`) |
|---|---|---|
| bid | `ads_apply_cap_<platform>_bid` | `ads_optimizer:<platform>:bid` |
| pause | `ads_apply_cap_<platform>_pause` | `ads_optimizer:<platform>:pause` |
| negative | `ads_apply_cap_<platform>_negative` | `ads_optimizer:<platform>:negative` |
| harvest | `ads_apply_cap_<platform>_harvest` | `ads_optimizer:<platform>:harvest` |

`<platform>` ∈ {`amazon_us`, `amazon_mx`}. Dos vocabularios sin mapeo era el
hueco (r2 grok 13); el mapeo es EXPLÍCITO y testeado.

### 5.3 Consumo y reintentos

- Se consume **AL APLICAR, ANTES del HTTP, UNA vez por operación lógica**.
- **Unidad = operación lógica**: harvest = 1 aunque sean 2 HTTPs (con test
  que lo demuestre).
- **REVERSAS EXENTAS** de quota (con test).
- **429 (rechazado sin procesar) → se reintenta SIN re-cobrar**: es el mismo
  intento del ledger. **5xx / fallo ambiguo → NO se reintenta** (r2 grok
  19: el espejo real del read client, no un "jamás retry" que quemaría el
  cap con throttling).
- **Huérfano `applying` conserva su cobro**; la reconciliación decide (§6).
- Si un probe consume quota o va exento: **pendiente** de 2.5 (el header no
  lo sella; lo auditable es `quota_cobrada` del ledger).

### 5.4 Cap agotado

- **Cortes esperan FIFO** (la fila `released` sigue vetable mientras
  espera).
- **Bids fuera de cap se DESCARTAN** (jamás reintentados): la selección
  bajo cap es sellada — prioridad por urgencia de hemorragia:
  **banda_menos_25 > banda_menos_12 > banda_mas_15**, y dentro de cada
  banda por **costo de la ventana de CORTES descendente** (`inputs.ventanas.cortes.cost`, la que mide la hemorragia; la banda se calcula sobre la ventana de bids — aclarado en la adjudicación 2.1 de ORBIT 05, H3). Los descartados se
  cuentan en el digest ("N bids fuera de cap hoy") — la ausencia de fila
  no se confunde con un bug porque el conteo lo declara.

### 5.5 Rampa día 1 y duplicación manual

- **Día 1 (por día y plataforma): 10 bids / 2 pauses / 5 negatives /
  2 harvests** (seeds 4.2).
- **Subida MANUAL por decisión del dueño tras un ciclo sin incidentes**
  (enmienda del dueño 2026-09-03, literal «no podemos ser ultra
  conservadores… un test es suficiente»; reemplaza la regla anterior de
  «duplicación cada 48h sanas»). "Sin incidentes" = ningún incidente NUEVO
  sin resolver: fila `failed` en la cola o el ledger, divergencia de
  readback (`verify_ok=false`) sin resolver, alerta de harvest failed. La
  catalogación fina de "resuelto" es del operador; la evidencia son las
  filas. El tamaño del salto lo fija el dueño, no una tabla.
- **El cap de bids es un FUSIBLE, no un freno** (sellado 2026-09-03): con la
  guarda `entidad_inerte` (BIDS 01) el motor decide ~13 bids US / ~31 MX por
  día, así que un cap de 40+ no bloquea operación normal — su función es
  cortar una avalancha anómala (bug o dato corrupto que quiera mover
  cientos). Por eso NO se retira: cuesta cero cuando todo va bien. Lo que
  protege de verdad cada mutación sigue siendo el readback por fila, el
  cooldown 7d y —para cortes— la ventana de veto.
- **Los caps de pause/negative/harvest miden "cuántos te pongo a revisar",
  no riesgo inmediato** (los cortes esperan 48h vetables). Medido
  2026-09-03: en los 4 ciclos live NO se generó ningún corte (la cola sigue
  vacía) — el cap 5/15 no ata nada; lo que ata es el umbral de CORTES 03
  (100 clicks + 40 USD/500 MXN: 1 sola hoja lo cumple en toda la cuenta).
  Decisión del dueño: no tocar cap ni umbral hasta tener una semana con la
  regla A' de BIDS 01 (que ataca a la misma población desde el bid).
- Cómo se duplica: nueva `config_version` (append-only, `app_admin`) con
  las claves `ads_apply_cap_*` mayores. OJO: el cap de una fila del día ya
  nacida NO se puede subir (sellado 8; PK `(motor, quota_date)`); el efecto
  rige desde la primera fila que nazca después del cambio (normalmente el
  día siguiente). Subir el cap del día en curso no está sellado → si la
  operación lo necesita, lo define 4.2 como admin, nunca el motor.

### 5.6 Quota visible y aviso de saturación (preflight 1.4, sellado 4)

Antes del primer cobro real (el cutover), el estado de la quota es
**visible** y el agotamiento **avisa** — sin "retry mañana" que ignore el
cap (el fail-closed de 4.2 se queda).

- **Lectura `used/cap` con su fuente** (`estado_quota` en `app/apply.py`):
  la única fuente de lectura en la app — reusa `motor_quota` (el vocabulario
  `ads_optimizer:<platform>:<kind>`) y la MISMA expresión de día UTC de
  `consume_quota` y del trigger (`(now() AT TIME ZONE 'UTC')::date`; jamás
  `CURRENT_DATE` ni fecha del cliente). Tres fuentes declaradas:
  - `fila_del_dia`: existe fila `(motor, hoy UTC)` — `used` y `cap` son los
    que rigen hoy. **El cap de la fila es INMUTABLE una vez nacida** (§5.5):
    subir el tope es config nueva que rige desde la próxima fila; leer aquí
    la config vigente haría mentir al dashboard.
  - `config_vigente`: sin fila hoy — cap resuelto igual que el trigger
    (`_cap_de_config`, misma resolución ORDER BY id DESC LIMIT 1).
  - `sin_clave`: la config vigente no trae la clave — `cap: null`,
    fail-closed **explícito** (no disfraz de rampa sana; §5.1).
  - `config_rota` (solo en la lectura de `/salud`): la clave existe pero su
    valor no es numérico — `estado_quota` revienta a propósito en el camino
    de cobro (ruidoso, jamás disfraz de cap infinito), pero la pantalla de
    lectura no muere entera: la forma rota queda **visible** con
    `cap: null` (no `sin_clave`, que mentiría: la clave SI existe) y las
    formas sanas siguen legibles (ADV-1, adversaria).
- **Superficie**: `GET /api/dashboard/salud` expone por plataforma la clave
  `quota`: `{kind: {used, cap, fuente}}` para las cinco formas
  (`bid/pause/negative/harvest/ubicacion`; lista `KINDS_QUOTA` en `app/apply_cuota.py`,
  espejo del CASE del trigger). DECISIÓN DECLARADA: vive en `/salud` (y no
  en `/api/ads-optimizer/status`) porque es la fuente que la pantalla
  `/salud` ya consume y donde 0002/notifica declaran la visibilidad
  ("VISIBLE en Salud"); la tarea 1.5 renderiza desde ahí sin fetch nuevo y
  no se agregan rutas.
- **Aviso de cap agotado (fail-silent, Telegram)**: el ciclo ejecutor avisa
  cuando un consumo lleva `used` **EXACTAMENTE al cap de la propia fila**
  (transición: el `RETURNING used, cap` del UPDATE atómico — `used == cap`
  de la fila, el que rige hoy; una config cambiada a mitad de día no
  adelanta ni cancela la transición) — por construcción ocurre UNA
  vez por `(motor, día)`, derivable de la propia fila de quota, sin
  variable en memoria ni tabla nueva. Los intentos posteriores rechazados
  por tope NO disparan nada. **Residuales declarados**: (1) una fila YA
  saturada al iniciar el proceso no re-avisa (nadie la consume con éxito →
  no hay transición); (2) si el ciclo muere por un 5xx ambiguo DESPUÉS del
  cobro que saturó, el aviso se pierde con el ciclo (la semántica sellada
  del aborto ya pierde TODO el digest de ese ciclo) — la saturación queda
  visible en Salud (`used == cap`, `fuente="fila_del_dia"`). Sin fecha en
  el texto del aviso: el día es la `quota_date`
  de la fila, visible en Salud (jamás `datetime.now()` del cliente). Más
  residuales (cross-review grok): (3) el cap del **cobro** sale siempre de
  la config vigente (sellado de `consume`): quitar la clave, ponerla en 0 o
  corrupta a mitad de día niega el cobro fail-closed aunque la fila del día
  conserve SU cap — Salud muestra la fila y el ciclo declara el rechazo
  (`fuera_de_cap` / `apply_error`); (4) un cruce de medianoche UTC entre el
  cobro que satura y la re-lectura del evento pierde ESE aviso
  (fail-silent).
- **Canal caído**: el fallo del envío deja la NOTA
  `notes['telegram']['cap_agotado']` del ciclo ejecutor (con
  `plataforma/kind` y `used/cap`) y JAMÁS degrada el ciclo — mismo
  contrato fail-silent del resto del canal (§10.2).

---

## 6. Reconciliación al inicio del ciclo, contra Amazon VIVO (sellado 13)

Corre al INICIO del ciclo, contra Amazon VIVO, con **identidad completa**:
**plataforma/profile + adGroupId destino + keyword_text + match_type** (r2
codex 7: el texto solo producía falsos "ya aplicada" — fixture señuelo en
otro ad group). Cubre harvest pendiente, negatives normales y `applying`
huérfanos del ledger.

Desde ARREGLOS 05 A corre de verdad **antes de la decisión** (TX2), con el
claim ya tomado. Hasta ese bloque corría dentro de la fase de apply, después
de decidir: una puja que Amazon sí aplicó pero respondió 500 dejaba la hoja
«en vuelo» en el ciclo siguiente, que la saltaba y, minutos después, la
confirmaba (§9.1). El orden es claim → conciliación → TX2 → TX3 → apply →
cierre.

**Evidencia en vivo (regla 8; log `out/regla8-negkeywords.log`):**
`POST /sp/negativeKeywords/list` con vendor
`application/vnd.spnegativekeyword.v3+json` responde 200 en AMBOS perfiles
(US y MX); contenedor `negativeKeywords`; paginación `nextToken` +
`totalResults`; item: `{adGroupId, campaignId, keywordId, keywordText,
matchType, state}`. La tarea 1.3 amplía `LIST_REQUEST_TYPES` con este path.

### 6.1 Matriz de reconciliación (celda por celda; la prueba 2.3)

| Estado local | Qué se consulta | Identidad completa exigida | Veredicto → acción |
|---|---|---|---|
| Cola `pending_veto` / `released` | NADA (no hay mutación en vuelo) | — | Sin acción: la ventana sigue su reloj (§1.4) |
| Ledger sin sello — bid (los bids NO van a la cola, §1.1) | readback GET fresco (keyword / product_target por id externo) | plataforma/profile + entidad + `new_value` quantizado | GET == pedido → confirmar (sellar ledger §4, resumen, `applied_cycle_id`); GET != pedido → divergencia → `failed` (nunca reenvía: el único escritor de bids es `aplica_bids`; la hoja se decide de nuevo con el bid leído); GET ambiguo/5xx → `failed` SIN reintento (conserva su cobro) |
| Cola `applying` huérfana — pause | GET fresco de estado | plataforma/profile + entidad | PAUSED → confirmar; ENABLED → `failed` y además, si hay una pausa propia verificada sin detectar → marcar `reactivacion_manual` (§3.3) |
| Cola `applying` huérfana — negative | negativeKeywords list (evidencia arriba) | plataforma/profile + adGroupId destino + keywordText + matchType | Desde ARREGLOS 05 B la lectura la clasifica el resolver único (`evento_desde_lectura_objeto`). Existe uno con identidad → confirmar por LIST **solo si el intento abierto trae su `ausencia_previa` de esa misma identidad**; el resumen guarda `platform_ack` con `fuente: list` y `procedencia: efecto_reconciliado`, sin fabricar un ACK remoto. Sin evidencia previa, con varios candidatos o con el ID del ACK sustituido → pendiente, nada se toca. Existe SOLO en otro ad group (señuelo) → `failed`. No existe → reintento (tope) o `failed`; el reintento nace con su evidencia |
| `harvest_job` fase `pending` | negativeKeywords list del ad group ORIGEN | plataforma/profile + adGroupId origen + keyword_text + match_type | Negativo NO existe → reintentar el POST (seguro: la fuente confirma que no está; el job en vuelo bloquea duplicados); existe → avanzar a `negative_created` |
| `harvest_job` fase `negative_created` | negativeKeywords list (origen) + keywords list (destino) | negativo origen + adGroupId DESTINO + keyword_text + match_type | Keyword destino existe → avanzar `exact_created`/`done`; no existe → reintentar POST keyword; **fallo definitivo → `failed` + reversa automática (delete del negativo) + alerta** (sellado 13) |
| `harvest_job` fase `exact_created` | keywords list del destino | plataforma/profile + adGroupId destino + keyword_text + match_type **y el `keyword_id` del ACK**, que no cambia | Desde ARREGLOS 05 B el ACK se guardó antes y el intento sigue abierto. El ID propio vive con su identidad → sellar `ok` y pasar a `done` / `hermanas_negadas`. Vive con OTRA identidad, o hay dos o más con la suya → identidad dudosa: pendiente, nada se escribe. No vive y queda exactamente uno con su identidad bajo OTRO ID → sustituido, es ajeno: no se adopta ni se borra; `failed` con reversa de lo propio vivo + alerta. No vive y no queda nadie → `failed` → reversa (§7) + alerta |
| `harvest_job` fase `hermanas_negadas` (F2, solo `resuelto_por = grupo`; excepción/terna conserva `exact_created → done`) | Hasta dos barridos lógicos paginados por ciclo: negativeKeywords LIST previo y, si hubo POST, posterior a todos los intentos; ambos batched y filtrados por el roster congelado (`adGroupIdFilter` preservado en cada página); nunca uno por hermana | por hermana: plataforma/profile + adGroupId hermana + keyword_text + `NEGATIVE_EXACT`, ignorando `ARCHIVED` | Antes del primer POST ya están confirmados decisión, cola, cooldown, fase y `hermanas_objetivo`. En el barrido previo, existe viva → adoptada `{"negative_id": <id>, "creada": false}` salvo que haya intento propio abierto, caso en que se reconcilia como `creada=true`; ausente → ledger `tipo=hermana`, sin quota, POST; cada identidad recibe máximo un POST por ciclo y tres en total, siempre tras LIST que demuestre ausencia. El barrido posterior confirma todas las creadas. Truncación, token repetido o filtro ambiguo → fail-closed, cero POST. Rechazo/ack sin id/tope/gate → pendiente con motivo, nunca `failed` ni reversa. `TOPE_CICLOS_HERMANAS = 3`, inicial = ciclo 1; `hermanas_ciclos` incrementa una vez por invocación completa persistida, no por barrido, y un crash antes del sello no cuenta. Al tope → `done` con `hermanas_pendientes` + alerta veraz. Máximo 3 identidades objetivo: grupo menos exacta menos origen. |
| Ledger sin sello — reversa / probe | El GET/list que corresponda al `tipo` | La misma identidad por kind | Resultado visible → sellar el ledger una vez (§4); ambiguo → `failed` |

Reglas de la matriz:

- **Gate de ancestros en los REINTENTOS (CAMPANA ACTIVA 01 · 1.6):** antes de
  cualquier HTTP de reconciliación (el readback de bids sin sello en
  `reconcilia_bids`, que ya no reenvía, y las mutaciones que sí reintentan los
  negatives applying huérfanos en `_reconcilia_negativas` y los jobs en vuelo
  de `reconcilia_harvest`), se verifica
  campaña y ad group ENABLED en el cache `ad_entity_state` con la MISMA
  función que la cola al liberar (`apply.gate_ancestros`; sin fila de state =
  fuera, regla 3). Si falla: sello `fallo:ancestro_no_enabled`, fila/job
  `failed` (una fila `applying` NO puede pasar a `discarded`; una `released`
  se descarta PRE-claim), sin HTTP ni cobro de cuota. Para harvest el ancestro
  gateado es el ORIGEN (el ad group de la fila); el destino del goal sigue
  sin gate de código (residual declarado). **Excepción posterior al evento de
  valor:** en `hermanas_negadas`, la decisión y la cola ya están confirmadas;
  un gate fallido deja `ancestro_no_enabled` como pendiente y al tope cierra
  `done` con alerta, nunca degrada el harvest a `failed`. Las pausas applying
  huérfanas no se gatean: solo LEEN estado, jamás reintentan mutación.
- La reconciliación NO reintenta mutaciones ambiguas: cierra el estado
  (`failed`); el ciclo siguiente re-decide la clave con datos frescos si
  sigue calificando (la clave terminal ya no está en vuelo). Excepción A.3:
  una hermana ambigua queda pendiente; el siguiente LIST primero adopta/sella
  si aparece y solo permite otro POST cuando la fuente demuestra ausencia.
- El señuelo en otro ad group JAMÁS cuenta como "ya aplicada" (regla 9:
  test con fixture señuelo).
- `harvest_job` nace AL LIBERAR el corte (primer paso del apply del
  harvest), jamás al decidir (r2 grok 8: nacer al decidir dejaba un
  `pending` eterno si el harvest se vetaba; la COLA manda, `harvest_job`
  es la ejecución). **Harvest vetado JAMÁS crea `harvest_job`.** Las
  transiciones de `harvest_job` las sella 0002 por trigger de UPDATE
  (función reemplazada por la 0038 en F2: gana `hermanas_negadas`).
- **Bid del harvest (sellado 14):** `new_value` congela el default; el
  sugerido de Amazon se consulta AL APLICAR (endpoint/cliente/guard: regla
  8 en vivo — unknown hasta entonces, §13), se clampea, se PERSISTE como
  intención en el ledger PRE-POST y queda en el ack; sin sugerencia →
  default (regla 3).

---

## 7. Reversas (regla 7 de diseño; sellado 12)

Ninguna acción irreversible sin su reversa implementada antes (regla 7):
**testeada antes en el mismo PR**.

| Mutación original | Reversa |
|---|---|
| bid | volver al bid que Orbit leyó en Amazon antes del PUT (`apply_attempt.bid_previo`); solo una decisión aplicada antes de la 0095 vuelve a `old_value`, el único valor registrado entonces (§7, reversa de bid) |
| pause | resume |
| negative | delete del negativo |
| harvest parcial (solo negativo creado) | delete del negativo |
| harvest completo (negativo + keyword) | delete de la keyword PRIMERO, delete del negativo DESPUÉS |
| harvest con hermanas (F2) | delete de la keyword PRIMERO, deletes SOLO de las hermanas con `creada = true` (las adoptadas con `creada = false` no se tocan), delete del negativo de origen AL FINAL |
| ajuste de campaña (BIDS 02 V.3) | regreso: PUT con la configuración COMPLETA de `antes_config_id` (un solo regreso por ajuste; `fuera_de_amazon` no tiene regreso sellado y no presenta botón) |

- Cada reversa vive en el ledger como **tipo `reversa`**, **exenta de
  quota** (con test), salvo el regreso de un ajuste de campaña, que vive
  en `campana_ajuste` con `regresa_a` (BIDS 02 V.3; operado por el dueño,
  fuera de quota). Las filas por hermana del camino de ida son
  **tipo `hermana`** (migración 0038; también exentas: `quota_cobrada =
  false`); la reversa de cada borrado es su propia fila `tipo='reversa'`.
  `tools/reversa_harvest.py --job` (A.3) ejecuta ese orden.
- **Una reversa NO limpia el cooldown**: la entidad origen queda fría 7d
  igual (r3 qwen, deliberado) — anti-loop: revertir y re-decidir lo mismo
  al día siguiente sería el ciclo tonto que el cooldown existe para
  impedir.
- El orden de reversa del harvest completo es SELLADO (keyword primero,
  negativo después) — test de orden (regla 9).
- La reversa con hermanas confirma cada delete por readback `ARCHIVED`/ausente,
  se detiene al primer fallo y es reanudable: al repetir salta solo los objetos
  con reversa ya confirmada. No borra una hermana adoptada ni el origen mientras
  quede una hermana propia sin confirmar. A.3 la prueba con `MockTransport`; el
  primer ensayo completo con ids reales requiere go nuevo del dueño en D.3.
- **Residual declarado (ADV-10, review adversaria de phase 2):** la
  reconciliación del harvest adopta por IDENTIDAD COMPLETA (grupo destino +
  texto + exact) y la reversa borra por **id externo** — si el dueño crea a
  mano una keyword EXACT con el mismo texto en el destino durante la
  ventana, el job puede ADOPTARLA y una reversa automática posterior
  BORRARÍA su keyword manual. Mitigación disponible HOY: el **veto dentro de
  la ventana** mata el job antes de que ejecute. Una marca de origen
  (p. ej. conservar el `keywordId` del ack propio y no adoptar ids ajenos
  salvo evidencia) es decisión nueva del dueño si el caso aparece.
  **Cerrado por ARREGLOS 05 B:** el ID del ACK es inmutable y la reversa solo
  borra un objeto si el resolver lo ve vivo con su identidad bajo ese ID. La
  keyword creada a mano ya no puede adoptarse como propia ni borrarse.

**Reversa sobre identidad comprobada (ARREGLOS 05 B).** Toda reversa —manual,
automática y de hermanas— relee antes de escribir y usa el mismo resolver
(`evento_desde_lectura_objeto`, `app/apply_estados.py`). Solo toca un objeto
si lo ve vivo con su identidad (grupo, texto y match) bajo el ID del ACK
propio. Un booleano de creación (`keyword_creada`, `negative_creada`,
`creada`) solo no autoriza nada. Lo propio que ya no vive se confirma por
lectura, sin HTTP, con una fila `reversa` sellada `ok` y `ack.conciliado`.
Lo sustituido (otro ID con la misma identidad) o dudoso queda pendiente y
sale cero DELETE ajeno: la reversa automática omite lo propio ausente y
sigue con lo propio vivo; la manual detiene el orden sellado.

**Reversa de bid (ARREGLOS 05 B).** Antes del PUT se relee la hoja. Si el
valor vivo no lo escribió Orbit —no es la última escritura suya en la hoja por
hora: ni su apply, ni el de otra decisión, ni la reversa de cualquiera; una
reversa confirmada sin envío no cuenta— es un cambio manual posterior y no se
envía (`confirmada: false`, cero PUT). La última escritura de la hoja manda
aunque cuelgue de una decisión anterior; pero si es de una anterior a la que
se revierte, no autoriza: es un valor residual. Si el valor vivo ya es el
previo, se confirma por lectura. Un intento de reversa abierto se resuelve
leyendo antes de otro envío; si la lectura inmediata tras el PUT no trae el
bid, el intento queda abierto con el ACK del PUT y la llamada siguiente lo
confirma leyendo, sin otro envío (la guarda del regreso no lo rechaza por
vigente mientras siga abierto). Que Orbit haya movido la hoja después con una
decisión propia no impide revertir: por eso el regreso del dueño sigue
revirtiendo la primera decisión de una racha. Una decisión cuyo apply divergió
no tiene un valor atribuible y no se revierte a ciegas.

**Negative conciliado (ARREGLOS 05 B).** `EfectoReconciliado` es distinto de
`CreacionPropia`: ausencia previa más aparición posterior no prueba autoría
absoluta frente a un creador externo concurrente. Permite la reversa manual
del efecto inequívoco, con su procedencia visible en
`decision_application.platform_ack`; nunca autoriza la limpieza automática
de harvest ni adopta un objeto preexistente. El ID de la reversa sale de la
confirmación durable de la decisión (su resumen sellado y, sin este, el ACK
remoto del último intento aplicado) y la procedencia, de la evidencia del
ledger.

---

## 8. Cliente de escritura `app/ads/write.py` (sellado 9; detalle en 1.3)

### 8.1 Allowlist default-deny — nada más que esto

| Operación | Path sellado (probe 2.5, 2026-08-26) |
|---|---|
| update bid de keyword | PUT `/sp/keywords` (body `{keywords: [{keywordId, bid}]}`) |
| pause/resume de keyword | PUT `/sp/keywords` (`state` del REQUEST: HIPÓTESIS `ESTADO_PUT_*`) |
| update bid de product_target | PUT `/sp/targets` (body `{targetingClauses: [{targetId, bid}]}`) |
| pause/resume de product_target | PUT `/sp/targets` (`state` del REQUEST: HIPÓTESIS `ESTADO_PUT_*`) |
| create negative exact | POST `/sp/negativeKeywords` (`matchType=NEGATIVE_EXACT`, `state=ENABLED`) |
| delete negative | POST `/sp/negativeKeywords/delete` (filtro de ids; archiva) |
| create keyword | POST `/sp/keywords` (`matchType=EXACT`, `state=ENABLED`, bid número) |
| delete keyword | POST `/sp/keywords/delete` (filtro de ids; archiva) |
| ajuste de campaña (BIDS 02 V.3) | PUT `/sp/campaigns` (body `{campaigns: [{campaignId, budget?, dynamicBidding?, offAmazonSettings?}]}`, vendor `application/vnd.spcampaign.v3+json`; nunca `state`) |

(r2 grok 4: 549 targets US + 861 MX reciben decisiones del motor y la v2
los olvidó.) Todo path fuera de la allowlist se rechaza — default-deny,
con test por path. Shapes de request/ack **fijados por el probe 2.5**
(§11d, ledger probe ids 1-20); única hipótesis pendiente: el `state` del
PUT de pause/resume.

### 8.2 Contrato del request

- **Payload de UN objeto**: multi-objeto rechazado.
- **Headers vendor (Content-Type/Accept) POR PATH de mutación** +
  **`Amazon-Advertising-API-Scope` del profile de LA plataforma de la
  decisión** (r2 grok 18: un apply MX con scope US escribe en la cuenta
  equivocada). Plataforma→profile sellado: scope equivocado imposible.
- **Presentación (sellado):** el bid viaja **quantizado a 2 decimales** y
  la moneda del payload se **verifica contra `goal.bid_currency`** antes
  del HTTP (regla 4).
- **Retry:** 429 reintenta SIN recobrar quota (mismo intento del ledger);
  5xx/ambiguo NO se reintenta (§5.3).

### 8.3 Quién puede construirlo

- El constructor exige **`modo_confirmado` re-resuelto POR DECISIÓN**
  (escalera + `goal.mode` + `enabled` + existencia — incluido el caso
  envelope-live/goal-shadow).
- **Solo `app/apply.py` y `tools/smoke_apply.py`** pueden construirlo:
  candado de imports con la excepción EXPLÍCITA en `test_architecture`
  (r2 codex 5). El smoke corre con `ORBIT_DSN_DECIDE`; sus filas de ledger
  nacen con la identidad del motor, tipo `probe` (sellado 23).
- **Excepción JEV ADS 03.** `app/bloqueo_dueno_efecto.py` también lo
  construye. El bloqueo es una acción del dueño, no una decisión del motor.
  Resuelve el modo igual que `aplica_ajuste_campana` (`perfil_aceptado_de`
  y `modo_confirmado="live"`) y no consume la quota `negative`.
- **El read client SIGUE rechazando PUT/PATCH/DELETE, con test** (r2: el
  atajo natural era relajar el guard viejo).
- 1.3 amplía `LIST_REQUEST_TYPES` con `/sp/negativeKeywords/list` (evidencia
  §6).

---

## 9. Ciclo e integración (sellados 11, 16, 21, 22)

- **Fase de apply DENTRO del lock**: el lock se libera DESPUÉS del apply
  (r2 grok 2: nadie recableaba `corre_ciclo` y el lock se soltaba antes de
  cualquier HTTP).
- **Heartbeat DURANTE mutaciones y readback** (mutaciones lentas no dejan
  morir el lease).
- **Guard `status='running'` en el cierre del envelope** (la mejora que
  `cycle.py` 166-171 anuncia como "de PR2").
- **Ownership-check del lock ANTES de cada HTTP**: lease perdido = abortar
  el apply **fail-closed** (r2 codex 1: el zombie post-TTL con apply son
  dos procesos escribiendo a Amazon). Test con zombie y sucesor
  concurrentes → solo uno muta (regla 9).
- **`HAY_MODULO_APPLY=True` se enciende en la tarea de integración (2.4)**,
  con el candado regla 9: escalera `shadow` → cero HTTP (mock registra); el
  DoD del cierre verifica la escalera en shadow.
- **Cache actualizado CON el readback (sellado 16):** la 0002 otorga a
  `app_decide` UPDATE acotado de `ad_entity_state`
  (current_bid/status/synced_at) que el apply ejecuta con lo LEÍDO tras
  confirmar — sin esto el ciclo siguiente calcula +15% sobre el bid viejo
  (regla 2: la fuente es Amazon y el readback ES de Amazon). El re-check
  "ya estaba" usa GET fresco, jamás el cache.
- **`applied_count` + cooldown por ciclo EJECUTOR (sellado 21):** el
  cooldown de `goals.py` pasa a mirar `applied_cycle_id` (el modo live del
  ciclo que EJECUTÓ, no del que decidió) — con test de punta a punta del
  caso decisión-shadow-aplicada-en-live; `applied_count` cuadra por ciclo
  ejecutor (invariante).

---

### 9.1 Recuperación del ciclo y aislamiento de fallos (ARREGLOS 05 A)

Para el dueño: un fallo de Amazon en una hoja ya no deja sin aplicar el resto
del ciclo, y si el apply no termina, el horario siguiente completa lo
pendiente sin volver a decidir ni repetir envíos.

**Flujo de un horario.** `atender_plataforma` (`app/cycle.py`) es la única
operación: toma el claim y elige entre tres cosas. Sin decisión comprometida
hoy abre un **origen** y lo corre entero. Con la TX3 de hoy comprometida y
decisiones live sin desenlace abre un **ejecutor de recuperación** (`resume_of`
= el origen): no toma el snapshot ni inserta decisiones (`decisions_count` 0),
aplica lo pendiente del origen y cierra. Con la TX3 de hoy comprometida y nada
pendiente no abre nada. La escalera en `off` o `shadow` no abre ejecutores.
`--forzar` (corrida manual) salta ese plan.

**El claim manda.** Se retiró la heurística de 3 horas sobre `running` y el
atajo que trataba `degraded` como día cerrado. Un `running` huérfano nunca
comprometió su TX3, así que no cuenta como decisión: el siguiente horario
reclama el lock cuando vence y lo cierra con su rastro.

**Ninguna espera del claim es infinita.** El claim, la TX3 y la cerca del sello
esperan como mucho 5 s el cerrojo de la fila (`lock_timeout` transaccional); si no
lo consiguen, la corrida se trata como ocupada y el sello como claim perdido: quien
no prueba a tiempo que es dueño no envía. El latido lleva 3 s y, si falla, el TTL
sigue siendo el respaldo. Así una conexión que quede con la transacción abierta
reteniendo la fila del claim no puede colgar un horario.
**Progreso durable.** La TX3 cierra el envelope y lo sella
(`optimizer_cycle.decision_committed_at`) en la misma sentencia, aunque el
lote válido traiga cero decisiones. El sello lleva el reloj de la decisión
de la corrida, no el de la base: un ciclo corrido con `--decided-at` de otro
día no cuenta como la decisión de hoy. Antes de sellar, la TX3 comprueba y
bloquea la fila del claim: el cierre se serializa con la toma del claim del
sucesor, y si el claim ya es de otro la transacción se deshace. Si el envelope
ya no es `running` (otro
owner lo reclamó), esa transacción se deshace con sus decisiones: un proceso
que perdió el claim no deja decisiones comprometidas. Una caída antes de TX3
no tiene sello y no se parece a un lote vacío terminado. Detalle del esquema,
disparador y reversa en `docs/DATABASE.md`.

**Quién es dueño.** Owner distinto por adquisición; se valida en la reserva
(cuota y fila del ledger), antes de cada HTTP y antes de cada sello. Un owner
vencido no sella: su intento queda sin sellar y la conciliación del sucesor
lo resuelve con una lectura. Un HTTP tardío no se considera cancelado por
haber vencido el lock; tampoco se repite. Toda confirmación pasa por una cerca: dentro
de la transacción que sella se lee la fila del claim con bloqueo, así que el
sello y un cambio de dueño se ordenan aunque el aviso llegue tarde (lectura
de vuelta en vuelo).

**Aislamiento por entidad y por fase** (cambia el aborto de lote que este
documento daba por deseado):

- Un fallo remoto de UNA puja (`AdsApiError`: 5xx, red o lectura de vuelta
  ilegible) la deja incierta: su fila del ledger queda **sin sello** (el
  rastro de §6.1), la decisión sin desenlace, y el lote sigue con la
  siguiente. En la cola de cortes y en las reactivaciones pasa lo mismo por
  fila: la fila queda `applying` con su ledger sin sello, que es lo que la
  conciliación ya sabía resolver.
- Un 5xx no autoriza repetir la misma mutación: una decisión con un intento
  `normal` no vuelve a salir por el aplicador (`ya_intentada`); solo la
  conciliación, leyendo, le pone desenlace.
- Una reactivación cuya reversa quedó sin sello se resuelve por lectura antes
  de cobrar cuota y volver a enviar: si Amazon ya habilitó la hoja, el intento se
  sella y no sale otro PUT. Si la lectura no trae el estado, el intento sigue
  abierto y la reactivación cuenta como pendiente de lectura: el origen no se
  marca completo y el horario siguiente vuelve a leerla. Lo mismo si es la lectura
  de vuelta del PUT la que no trae estado: ese intento queda abierto, no sellado
  como fallo, y la hoja cuenta como pendiente de lectura.
- Cada fase (encolado, pujas, cortes, reactivaciones) deja su resultado en
  `notes.apply` antes de pasar a la siguiente, así que un fallo global no
  borra lo ya hecho.
- **Fallo global aborta las fases que faltan**: perder el claim, la base
  indisponible, la identidad o los permisos de Amazon inválidos. Un 403, o un 401 que sigue
  tras refrescar el token, en cualquier mutación (puja, corte, harvest,
  reactivación) es ese fallo global: el intento queda sellado con su rechazo y
  detrás no sale otra. Un 400 sigue siendo el rechazo de esa hoja. Si el
  rechazo llega durante la reversa automática de una cosecha, el trabajo se cierra
  como fallido antes de propagar: la recuperación no vuelve a crear la keyword. El
  negativo del origen queda sin retirar y consta en el detalle. No hay un
  `except Exception` que siga mutando. Que la fábrica no encuentre perfil, o
  un fallo de la API, no impide comprometer decisiones: se anota
  `apply_error`, no sale ninguna mutación y el horario siguiente abre el
  ejecutor.

**Recuperación.** El origen guarda `apply.completo` cuando sus fases
terminaron; si falta o queda alguna decisión sin desenlace, el horario
siguiente abre un ejecutor (la vista de huérfanas no ve reactivaciones ni
cortes en cola). El ejecutor solo intenta lo que sigue sin desenlace: una
decisión que ya lo tuvo sin intento (`modo_no_live`, `choque_clave`,
`vigencia_vencida`) no se reevalúa aunque sus condiciones hayan cambiado; al
terminar bien, marca el origen y revalida los cortes con el target de ese
origen. La evaluación de producto del origen no cuenta como vigente: un
ejecutor no evalúa, así que una pausa económica decidida por margen de
producto espera (`espera_target`) al ciclo que sí la evalúe. Antes de cada escritura nueva se vuelven a mirar goal, modo,
campaña y ad group habilitados, claim y lectura viva del bid. El ejecutor
reencola solo los cortes que quedaron sin fila; los que ya están en la cola
conservan la suya. `decision_application.applied_cycle_id` sigue sellando al
ejecutor que confirmó, `applied_count` cuadra por ejecutor, y el cupo diario es
el mismo: una recuperación no abre otro. El digest del ejecutor nombra el ciclo
de origen y no repite la contribución del día.

**Vigencia de lo ordinario.** Una decisión es elegible solo el día en que se
decidió. Al cambiar el día, el ciclo concilia los intentos ambiguos anteriores
(leyendo) y lo que nunca se intentó deja de ser elegible con
`decision_sin_aplicar.vigencia_vencida`; no se borra ninguna decisión y el
ciclo nuevo decide con datos frescos. Solo aplica a ciclos con sello de TX3:
la historia anterior a la migración no se reclasifica.

Regresiones: `tests/test_arreglos05_a_ciclo.py`
(`comprobar.sh N a`). Límites declarados: una tormenta de 5xx en los PUT deja
cada puja del lote incierta y todas se concilian con lecturas en el ciclo
siguiente; el aviso del día de temporada y el aviso de target pertenecen al
ciclo que decidió y un ejecutor no los repite. Las pantallas de «último ciclo»
(Salud, `/status`, el chrome del dashboard y el target vigente) eligen el
ciclo de mayor `id` sin mirar `resume_of`: mientras un ejecutor sea el más
reciente de su plataforma lo muestran con `decisions_count` 0, y Salud no
muestra el target de ese día. Pendiente de un bloque que toque esas pantallas
y sus bancos de prueba.

### 9.2 Modelo explícito de estados de un cambio enviado a Amazon (ARREGLOS 05 A, B y C)

Todo cambio enviado a Amazon (puja, corte, pausa de producto, reversa de
reactivación, reversa manual, creación y lectura de vuelta de cosecha y
desenlace de reversa de cosecha) comparte un único dueño de transiciones en
`app/apply_estados.py`. Las reglas ya no se
reparten en contadores ad hoc, flags locales ni consultas `HAVING` sobre el
ledger: los ejecutores derivan el estado desde los hechos del ledger con
`estado_inicial_desde_hechos(...)` y consultan la tabla pura
`TABLA_TRANSICIONES` mediante `decidir(estado, evento)` (o sus atajos
`transicion_desde_error` / `transicion_desde_status`).

**Estados (`EstadoCambio`, 12):** `pendiente`, `en_vuelo` (exclusión de sesión
activa en otra ruta vía `candado_reversa_pause`), `incierto` (intento abierto
sin sello), y nueve estados terminales: `aplicado`, `rechazado`,
`pausado_por_dueno` (`RESULTADO_PAUSADA_POR_DUENO = 'omitida:pausada_tras_habilitar'`),
`archivado`, `sin_identidad`, `tope_intentos` (`TOPE_INTENTOS_CAMBIO = 3`,
re-exportado como `apply.TOPE_INTENTOS`) y, desde ARREGLOS 05 B, `ajeno`
(otro objeto ocupa hoy la identidad del propio;
`RESULTADO_IDENTIDAD_SUSTITUIDA = 'fallo:identidad_sustituida'`) y
`movido_por_dueno` (otra mano movió la puja después) y, desde ARREGLOS 05 H,
`cupo_ciclo_agotado` (el ciclo de origen ya intentó sus 150 pujas ordinarias).
Prioridad fija al derivar el estado: `en_vuelo` > `incierto` > terminal
(incluido `ajeno`) > `tope_intentos` > `pendiente`; `cupo_ciclo_agotado` no se
deriva de hechos de la decisión, se alcanza por el clasificador de la reserva.

**Eventos (`EventoCambio`, 17):** `nuevo_horario`, `ok_confirmado`,
`no_aplicado_en_amazon`, `error_4xx_determinista`, `error_5xx_o_red`,
`rechazo_identidad` (401 persistente o 403), `pausa_manual_dueno` (caché vio
`ENABLED` tras iniciar el intento y Amazon ahora muestra `PAUSED`),
`entidad_archivada`, `entidad_sin_identidad`, `dueno_desplazado` (claim
perdido o cerrojo indisponible), `intentos_agotados`, `operacion_en_curso` y,
desde ARREGLOS 05 B, `identidad_sustituida` (el ID propio no vive y queda
exactamente un vivo con su identidad bajo OTRO ID), `identidad_dudosa` (el
ID propio vive con otra identidad, o hay dos o más vivos con la esperada y
ninguno es el propio) y `cambio_manual_dueno` (el bid vivo no lo escribió
Orbit) y, desde ARREGLOS 05 C, `rechazo_identidad_definitivo` (el ACK
durable de un intento abierto es un 401/403: Amazon no procesó la mutación y
la operación puede reintentarse tras sellarlo) y, desde ARREGLOS 05 H,
`cupo_ciclo_agotado` (hecho del ledger: el ciclo de origen llegó a 150
intentos ordinarios).

**Acciones (`AccionCambio`, 10):** `enviar`, `leer_resultado`,
`sellar_aplicado`, `sellar_rechazado`, `contar_intento`, `mantener_incierto`,
`sellar_pausado_dueno`, `sellar_terminal`, `no_tocar` y `abortar_fase`. Cada
casilla `(estado, evento)` devuelve una única `Transicion(accion,
estado_siguiente, origen_incompleto, sella_intento, propaga_aborto)`. La
tabla tiene 204 casillas (12 estados por 17 eventos).

**Clasificadores puros (ARREGLOS 05 B).** `evento_desde_lectura_objeto` es el
único resolver de identidad: crea, lee de vuelta, concilia y revierte con la
misma regla (ID del ACK propio, grupo, texto y match). `evento_desde_lectura_bid`
clasifica el bid vivo respecto de lo que Orbit escribió.
`envia_tras_lectura` traduce lo leído justo antes de enviar: solo lleva a
`enviar` cuando el cambio todavía no está en Amazon y la tabla, consultada de
nuevo con `nuevo_horario`, lo ordena.

**Invariantes de la tabla** (probados sobre las 204 casillas en
`tests/test_arreglos05_a_estados.py`):

1. **Lo incierto se lee antes de reenviar:** ninguna casilla de `incierto`
   emite `enviar`, y ninguna casilla con `sella_intento=False` puede dejar
   `origen_incompleto=False`. Ante `nuevo_horario` o `intentos_agotados` ordena
   `leer_resultado` como primer paso de todo horario en `_atiende` bajo el claim
   (antes de saltar en `shadow` el mismo día o cerrar `skipped` en `off`, con
   cualquier modo de temporada o global y sin marcar `apply.completo` en un
   origen `live` desde una lectura en apagado; los apagadores solo impiden
   `enviar` y abrir ciclos de escritura), y ante `error_5xx_o_red` conserva
   `incierto` con `origen_incompleto=True` y `sella_intento=False`.
2. **Tope único de 3 intentos por pausa:** `TOPE_INTENTOS_CAMBIO` (3) es la
   única fuente para `apply.TOPE_INTENTOS`, `aplica_reactivaciones` y
   `temporada_io.sql_pausas_de_baja`. Un tercer intento abierto se lee primero
   antes de entrar a `tope_intentos` sin cobrar cuota ni emitir un cuarto PUT;
   si quedó abierto en el último horario UTC del día, `reconcilia_reversas_pause`
   lo recupera por lectura en `_fase_reconciliacion` al abrir el origen del día
   siguiente, independientemente de la elegibilidad para un nuevo envío.
3. **Lo pausado por el dueño no se reactiva:** `pausado_por_dueno` es
   absorbente ante `nuevo_horario` (`no_tocar`) y nunca se sella como
   `aplicado`.
4. **Rechazo de identidad (401/403) aborta la fase:** en los 11 estados
   `rechazo_identidad` ordena `abortar_fase` con `propaga_aborto=True`; ninguna
   mutación posterior sale. En `incierto` no sella (`sella_intento=False`).
   `rechazo_identidad_definitivo`, que solo nace del 401/403 ya guardado en el
   ACK de un intento abierto, sella `rechazado` en `incierto`
   (`sella_intento=True`) y permite otro intento registrado; un 5xx o una
   respuesta perdida siguen siendo inciertos y se leen antes de reenviar.
5. **Dueño desplazado jamás sella:** en los 11 estados `dueno_desplazado`
   ordena `abortar_fase` con `sella_intento=False` y `propaga_aborto=True`.
6. **Operación en vuelo ajena no se toca:** en `en_vuelo`, ningún evento
   ordinario concilia ni reenvía (`no_tocar`, `origen_incompleto=True`).
7. **Lo ajeno nunca se toca (ARREGLOS 05 B):** `ajeno` es absorbente, ninguna
   casilla con `identidad_sustituida` envía y un intento abierto lo sella
   como terminal sin confirmarlo. Lo dudoso queda pendiente: nada se sella y
   el origen sigue incompleto.
8. **Una puja que otra mano movió no se revierte (ARREGLOS 05 B):**
   `movido_por_dueno` es absorbente y `cambio_manual_dueno` nunca ordena
   enviar ni confirmar.
9. **El tope del ciclo no envía (ARREGLOS 05 H):** con el cupo de 150 pujas
   ordinarias agotado, `cupo_ciclo_agotado` ordena `no_tocar` en `pendiente`
   (terminal `cupo_ciclo_agotado`) y `leer_resultado` en `incierto`; ninguna
   casilla de ese evento emite `enviar`. El clasificador
   `transicion_de_reserva_cupo` consulta la tabla: solo `ENVIAR` deja seguir
   al cupo diario y a la intención durable.

**Regla de integración de llamadores:** todo llamador pasa los cuatro hechos
observables obligatorios a `estado_inicial_desde_hechos(...)` (sin defaults
que descarten conteos) y ramifica exclusivamente por `transicion.accion`
(nunca por `transicion.estado_siguiente`). En particular, solo `ENVIAR`
autoriza emitir un PUT, solo `SELLAR_APLICADO` atribuye una confirmación al
ejecutor en curso, y toda lectura de vuelta de reversa (inmediata tras PUT y
de conciliación) pasa por el mismo clasificador `_aplica_lectura_reversa` +
`TABLA_TRANSICIONES` para persistir desenlaces terminales (`fallo:entidad_*`)
desde el primer LIST. El chequeo estructural `/correct` en
`tests/test_arreglos05_a_estados.py` hace cumplir estas reglas sobre los 15
módulos llamadores, y prohíbe fuera de `app/apply_estados.py` el literal
`fallo:identidad_`.

**Límites del modelo:**
- Las fronteras humanas explícitas (`reversa_manual` y `/api/fabrica/retiro/ejecutar`
  con `AutorizacionHumana` / `decision_id=None`) consultan la tabla pero
  traducen el rechazo a respuesta HTTP estructurada (`confirmada: false` o
  resultado por anuncio) en vez de responder 500 o dejar una intención abierta
  al vigía.
- Si el 401/403 ocurre durante el DELETE compensatorio de una cosecha, el
  trabajo se cierra fallido antes de propagar y el negativo de origen queda
  sin retirar (consta en el detalle).
- **Límite de autoría de la reconciliación (ARREGLOS 05 B):** ausencia previa
  más aparición posterior no prueba autoría absoluta frente a un creador
  externo concurrente. Por eso `EfectoReconciliado` (confirmación por LIST
  con `procedencia: efecto_reconciliado`) es distinto de `CreacionPropia`
  (ACK remoto con su ID): el primero permite la reversa manual del efecto
  inequívoco con su procedencia visible y nunca autoriza la limpieza
  automática de harvest ni adopta un objeto preexistente. En la cosecha, una
  keyword que aparece tras un intento propio sin ACK se adopta como
  `incierta` y no entra en el plan de reversa.
- **Lo confirmado por lectura (ARREGLOS 05 B):** cuando una reversa encuentra
  que lo propio ya no vive, nace una fila `reversa` sellada `ok` con
  `ack.conciliado` y su `fuente`. Es un ack que declara su fuente, no un ACK
  remoto; cuenta como reversa hecha y la reanudación no la repite.
- **Una reversa con la lectura de vuelta sin estado (ARREGLOS 05 B):** el
  intento queda abierto, conserva el ACK del PUT y se sella `ok` cuando una
  lectura posterior confirma el destino; no se repite el PUT. La guarda del
  regreso lee ese intento abierto antes de comparar el vigente, así que la
  ingesta que sincroniza el destino no lo convierte en un 409.
- **Un job que cierra fallido no deja intentos abiertos (ARREGLOS 05 B):**
  `_falla_job` sella en su misma transacción los intentos abiertos del job.
  `ok` solo lo pone la lectura que verificó el objeto: una creación que cerró
  sin lectura de vuelta conserva su ACK y lleva el motivo del cierre; una
  reversa con la respuesta perdida se sella `fallo:reversa_sin_verificar`.
- **El regreso del dueño usa el destino efectivo (ARREGLOS 05 B, migración
  `0096`):** la guarda que impide bajar la puja, la respuesta y `v_cambio_bid`
  usan el bid que la reversa restauró (el del payload del intento `ok`), no
  `decision.old_value`. Un intento abierto se resuelve primero solo por
  lectura; la guarda vale solo para un envío nuevo, compara con el destino
  cuantizado y responde 409 si el vigente ya es el destino.
- **Reposición durable por fila (ARREGLOS 05 C):** la creación de la keyword
  repuesta y su reversa usan la MISMA tabla, sin estados nuevos y con un solo
  evento nuevo (`rechazo_identidad_definitivo`).
  Dos adaptadores viven en `app/apply_estados.py`:
  `resultado_terminal_reposicion` (un `fallo:rechazo` definitivo no cierra la
  operación: el archivo sigue en `applied` o en `repuesto` y admite otro
  intento registrado con el mismo tope de 3) y
  `evento_reposicion_desde_lectura` (el ID del ACK omitido por una lectura
  completa, un duplicado/preexistente, una campaña, un bid o un estado que no
  cuadran con el payload son `identidad_dudosa`: nada se sella ni se reenvía;
  en una reversa abierta, el ID propio todavía vivo es incertidumbre, no un
  «no aplicado» que autorice otro DELETE). El ledger
  `keyword_reposicion_intento` (migración `0097`) guarda la intención antes del
  HTTP con su payload exacto, el ACK y el ID antes del readback y el sello una
  sola vez; el índice único parcial y el lease por fila impiden dos intentos
  abiertos y hacen que dos CLI no creen dos objetos. `app/ads/archivar.py`
  expone `reponer_keyword` / `revertir_reposicion`; la implementación vive en
  `app/ads/reposicion.py` por el presupuesto de 900 líneas. El lector estricto
  exige que `totalResults` cuadre con lo acumulado antes de aceptar ausencia
  (una pagina vacia con total pendiente no autoriza otro POST), y un 200/207
  con cuerpo JSON que no sea objeto no es rechazo: deja el intento abierto.
- La tabla completa (204 casillas desde ARREGLOS 05 H), el mapa de los
  hallazgos de revisión a su casilla y la demostración por nivel `/correct`
  viven en `docs/evidencia/arreglos-05/A/estados.md`; la ampliación del
  bloque B, en `docs/evidencia/arreglos-05/B/resultado.md`; la del bloque C,
  en `docs/evidencia/arreglos-05/C/estados.md`.

**Cola de cortes (ARREGLOS 05 E).** La disponibilidad de una clave de efecto
`(platform, ad_entity_id, familia, search_term)` NO es una casilla de esta
tabla: es una precondición de encolar, no un cambio enviado a Amazon. Por eso
el bloque E no agrega estados ni eventos y las 176 casillas siguen intactas.
La decide el esquema (índice `apply_queue_live_efecto_unico` para el efecto
live y trigger `apply_queue_clave_vigente` para la práctica shadow vigente) y
la lee `apply_cola._SQL_CLAVES_BLOQUEADAS` (y su espejo en `productos_io`). Una
práctica shadow vencida no bloquea y conserva su historia. El modelo por camino
y el papel del índice están en `docs/evidencia/arreglos-05/E/estados.md`.

### 9.3 Tope de 150 pujas ordinarias por ciclo (ARREGLOS 05 H)

Para el dueño: un ciclo puede intentar hasta 150 pujas normales; una
recuperación no reabre el cupo y una puja que no entra queda con su motivo
auditable, sin frenar los cortes ni la temporada.

- **Fuente única.** El cupo se cuenta del ledger `apply_attempt`
  (`tipo='normal'`) sobre las decisiones `kind='bid'` del ciclo de **origen**
  (`decision.cycle_id`, no el ejecutor) y la plataforma. No hay contador en
  memoria ni tabla nueva: cada intento durable consume, incluido el incierto
  (sin sello), el rechazado y el de una caída antes o después del HTTP. Las
  reversas (`tipo='reversa'`) no cuentan.
- **Reserva e intención en la misma transacción.** Antes del cupo diario, del
  ledger y del PUT, `reserva_cupo_ciclo` (`app/apply_cuota.py`) bloquea la fila
  del ciclo de origen (`SELECT … FOR UPDATE`, espera acotada y fallo cerrado si
  no la consigue) y cuenta. El cerrojo se suelta en el `commit` que hace el
  aplicador justo antes del HTTP, así que dos procesos del mismo origen se
  serializan y el intento ya es visible para el segundo. La reserva que
  encuentra 150 no gasta cupo diario ni abre otro ciclo: deja
  `decision_sin_aplicar.motivo = 'tope_ciclo'` con `detalle = {usados, tope}`.
- **TEMPORADA exenta por marcador congelado.** Solo la entrada y el regreso
  (`inputs.motivo` en `entra_temporada_baja`/`sale_temporada_baja` **y**
  `inputs.temporada_episodio_id` presente) no consultan el tope. Un ajuste a
  media baja o un `Regresar` ordinario (Recupera) cuentan; si el marcador falta,
  la puja cuenta como ordinaria. La prioridad de TEMPORADA (`orden_bajo_cupo`)
  y el cupo diario siguen vigentes: `cap 0` o clave ausente frenan incluso la
  entrada exenta.
- **El modelo de estados.** El tope es un evento del ledger
  (`cupo_ciclo_agotado`) con estado terminal propio en la tabla única (§9.2);
  `transicion_de_reserva_cupo` consulta la tabla y solo `ENVIAR` deja seguir.
  La migración `0099` agrega el motivo al CHECK cerrado de
  `decision_sin_aplicar`; no hay DDL sobre intentos ni ciclos.

Regresiones: `tests/test_arreglos05_h_tope_ciclo.py`,
`tests/test_arreglos05_h_estados.py` y `tests/test_arreglos05_h_migracion.py`
(`comprobar.sh N h`). Modelo por camino y foto de producción en
`docs/evidencia/arreglos-05/H/`.

### 9.4 Ajustes automaticos por ubicacion (AUTO-04)

El motor de ubicaciones evalua cada ciclo los tres multiplicadores de puja por
campana y guarda el veredicto en `ubicacion_evaluacion` (append-only, migracion
0104). En `shadow` nunca toca `campana_ajuste` ni `v_cambio_bid`; la frontera
`campana_ajuste_0104_frontera_roles` lo garantiza en la base.

En `live`, `app/apply_ubicacion.py` corre en TX4 despues de que las pujas del
ciclo de origen cerraron. Si quedaron pujas pendientes, las evaluaciones se
apartan con `pujas_pendientes`. Para cada movimiento verifica en este orden:
modo y goal frescos, configuracion juzgada vigente, tope de campanas en espera
de 7 dias, lectura viva de Amazon (un cambio en consola descarta sin gastar
cuota) y cuota `ads_apply_cap_<platform>_ubicacion` (sin clave falla cerrada).
Despues escribe la intencion pre-HTTP con `evaluacion_id` y aplica sobre una
conexion dedicada `autocommit=False` que retiene el candado durante el `PUT`.

El desenlace se decide por observacion, no por el tipo de error:

- Si el `PUT` no llego a intentarse por un motivo distinto de rechazo de
  identidad (cambio en consola, lectura incompleta, cuota, tope o error remoto
  no-auth), la evaluacion se cierra en `ubicacion_sin_aplicar` con su motivo.
- Un rechazo de identidad (401/403/`AdsAuthError`) o un fallo de base aborta la
  fase **antes** de escribir en `ubicacion_sin_aplicar`: la evaluacion #1 y las
  siguientes quedan pendientes para que el ejecutor de recuperacion del mismo
  dia las retome en orden (si el rechazo llego tras insertar `campana_ajuste` en
  la segunda lectura o durante el `PUT`/readback, la fila pendiente queda para
  reconciliacion y las siguientes para recuperacion).
- Si el `PUT` empezo y no confirmo, la intencion queda pendiente.
  `reconcilia_automaticos` lee Amazon (sin `PUT`) al inicio del siguiente ciclo
  y tambien en `shadow`/`off` o en el horario siguiente del mismo dia
  (`ciclo_id=None`): muestra el destino, se sella revalidando el claim antes de
  confirmar; muestra otro valor legible, se cierra con `error_put`; lectura
  ilegible, espera. En `_fase_reconciliacion`, los errores transitorios de
  lectura de ubicaciones (5xx/429/timeout) quedan aislados en
  `notes.apply.ubicaciones_reconcilia_error` sin cancelar pujas, cortes ni
  reactivaciones, mientras 401/403/`AdsAuthError` conserva el fallo global
  (`aplicador=None` + `apply_error`).
- Tanto la reconciliacion como `aplica_automaticos` reutilizan el cliente HTTP
  unico de `Aplicador` (con `guard_http` pre-HTTP y cierre explicito al salir).

`ubicacion_io.sql_orden_viva` es el unico predicado de orden viva: una
intencion automatica cerrada en `ubicacion_sin_aplicar` no bloquea guardas
manuales, `ajuste_en_vuelo` ni la reconciliacion. La reversa es el boton
**Regresar** de **Donde poner el dinero**, como cualquier ajuste confirmado.

El encendido a `live` exige la compuerta de la spec (seccion 9): ajuste manual
y regreso reales en MX y US, 14 dias de practica con
`python -m tools.auto04_verifica replay` en cero discrepancias y los caps
sembrados con aprobacion de David.

### 9.5 Presupuestos automaticos (AUTO-05)

La redistribucion de presupuesto diario y los cambios autorizados del total corren
en `app/apply_presupuestos.py` y `app/presupuesto_reversa.py`, compartiendo el
nucleo de mutacion `PUT /sp/campaigns` (`envia_put_presupuesto`) y el candado
`campana:<campana_id>:presupuesto_diario` de `app/apply_ajustes.py`.

- **Modos independientes de bids:** solo `ads_presupuesto_<plataforma>` y
  `ads_presupuesto_grupo_<grupo_id>` gobiernan presupuestos (el nivel mas
  restrictivo manda). `ads_optimizer_mode` en `off` o `shadow` no impide crear ni
  aplicar lotes presupuestarios `live`, reconciliar intentos abiertos ni ejecutar
  reversas autorizadas (`cliente_presupuesto` vive separado del `aplicador` de
  bids).
- **Precedencia de `cambio_total`:** al abrir la fase presupuestaria,
  `procesa_autorizaciones_pendientes` lee `presupuesto_autorizacion_total` vigentes
  sin lote `live` ordenadas por `id` y ejecuta `crea_lote_cambio_total` antes de
  `redistribucion`. Si crea el lote o falla por base/revision/lote abierto, ese
  grupo queda fuera de `redistribucion` en esa fase. El vencimiento frena nuevos
  PUT (`autorizacion_vencida`), pero nunca frena reconciliacion ni reversa.
- **Validacion conjunta y orden externo:** antes del primer PUT de un lote, una
  lectura conjunta por `/sp/campaigns/list` valida presupuesto, moneda, grupo,
  plataforma, estado `ENABLED`, propiedad del campo y orden posterior unificado. Si
  cualquier campana (incluida la receptora) fue alterada, el lote entero hace cero
  PUT y queda `invalidado`. Las reducciones (donantes) siempre se aplican y
  confirman antes que los aumentos (receptoras).
- **Candado durante HTTP y revalidacion:** cada decision corre en conexion dedicada
  `autocommit=False`, retiene el candado `campana:<id>:presupuesto_diario` desde la
  revalidacion de modo/orden posterior/lectura individual hasta el commit del sello
  final, y commitea `apply_attempt` antes de enviar el PUT. Si el modo cambia a
  `off` o `shadow` entre donante y receptora, no nace otro intento ni PUT.
- **Orden posterior unificado:** compara `campana_ajuste(clase='presupuesto')` que
  cambie presupuesto (`creado_el`, prioridad 1) y `decision(kind='budget')` de
  lotes `live` pendientes o confirmadas (`decided_at`, prioridad 0) por
  `(timestamp_utc, prioridad, id)`. Manual gana en empate exacto; ubicacion,
  `shadow` y otras campanas no invalidan.
- **Fallos, reconciliacion y 401/403:** un timeout/5xx/429 o readback ambiguo deja
  el intento abierto (`incierto`) y detiene el lote; `reconcilia_presupuestos` solo
  lee (cero PUT) y confirma destino, marca `ok:no_aplicado` o registra
  `cambio_externo` via `apply_estados.decidir`. Un 401/403 sella `fallo:auth_*`,
  consume evidencia y nunca reanima el lote al recuperar acceso (`rechazado`
  terminal sin efectos; `compensacion_pendiente` con efectos previos).
- **Reversa separada admin/motor:** `POST /api/ads-optimizer/presupuesto-lote/{lote_id}/revertir`
  exige token, actor y `REVERTIR LOTE` y solo inserta
  `presupuesto_reversa_autorizacion` como `app_admin` (sin DSN de motor ni cliente
  Amazon). El ciclo (`app_decide`) ejecuta `revierte_lote` creando o reutilizando
  su unico lote `tipo='reversa'` enlazado 1:1, reduciendo todas las receptoras
  antes de restaurar donantes, exigiendo que el total proyectado nunca supere
  `original.total_antes` ni el limite vigente y respetando ordenes posteriores.
  Ejecuta en `live` y en `off` (sin abrir politica nueva) y nunca en `shadow`.

## 10. Superficies: auth de escritura, veto, Telegram, goals (sellados 18-20, 26)

### 10.1 AUTH de escritura (sellado 18)

- **Token estático** en TODO endpoint de escritura: secrets `0600` ro,
  `register_secret`, `compare_digest`, **solo header** (query string no
  autentica, con test). Rotación: §11b.
- Los endpoints de escritura usan **`ORBIT_DSN_ADMIN` vía dependencia nueva
  `ConexionEscritura`** (3.1 lo cablea; 4.1 divide env por servicio).
- **Los candados OpenAPI solo-GET se actualizan a la lista sellada GET +
  escrituras autenticadas** (sin eso, CI rojo o el veto escondido).
- `/run` = Reject formal; docstring de `api.py` corregido.
- **Endpoint de veto (admin):** transición a `vetoed` con actor
  (`vetoed_by`), rastro y `vence_el` editable al vetar; corre como admin
  (el trigger de §1.5 lo exige). UI mínima de veto (Phase 3): cortes
  pendientes + vencimiento + botón vetar con bloqueo editable, auth de
  18, XSS cubierto (regla 9).

### 10.2 Telegram (sellado 19)

`app/notifica.py` (nuevo), **fail-silent**: aviso al encolar (con
vencimiento), digest mínimo por ciclo ejecutor, alerta de harvest failed.
Un fallo del canal → warning + **NOTA en `notes` del ciclo** (visible en
Salud) — el silencio del canal jamás es invisible; jamás tumba el ciclo.

### 10.3 Goals amigables (sellado 26)

CLI (`app.cli goals set`) + endpoints write (target/enabled/floor/ceiling
**y los campos `harvest_*`** — dashboard-01 Phase 3 los pide) con auth de
18. `goal` = UPDATE con `updated_at` explícito; config = fila nueva; **una
sola implementación CLI/endpoint** (regla 1).

Piso/techo del goal: los defaults se resuelven **POR MONEDA** con
`DEFAULTS_POR_MONEDA` (app/optimizer/goals.py: USD 0.10/2.50, MXN
1.00/45.00, otra moneda = error — sellado 2 del plan ORBIT 05 preflight,
spot-check 4.4). Desde la migración 0003 el esquema ya NO trae `DEFAULT`
en `bid_floor`/`bid_ceiling`: todo INSERT de goal lleva piso/techo
explícitos (el que los omite REVIENTA — jamás nace en USD), y
`edita_goal` resuelve por moneda cualquier piso/techo efectivo ausente
antes de persistir.

---

## 11. Procedimientos operativos

### 11a. Alta de una familia harvest nueva (sellado 15)

Regla sellada: **un goal por config** (un goal de plataforma solo admite UN
destino — por eso US tiene DOS goals scope=campaign).

1. En Amazon: campaña manual + ad group destino ACTIVOS (el DoD del seed
   exige destino con `status='ENABLED'` — harvest a campaña pausada gasta
   quota sin servir; destino PAUSED rechazado por el DoD).
2. Correr el sync de estructura y resolver el **`ad_entity.id` POST-sync**
   (los ids citados en sesión son PK internas de referencia; jamás sembrar
   ids sin verificar contra la base).
3. Crear el goal (`app_admin`) con `harvest_campaign_id`,
   `harvest_ad_group_id`, `harvest_default_bid` — el CHECK all-or-nothing
   de 0001 exige la config completa o nada (sin placeholders: la decisión
   HARVEST se salta con motivo). Vía amigable: §10.3.
4. Sembrar/verificar el cap `ads_apply_cap_<platform>_harvest` (§5.2) y el
   fallback del bid (MX: 10.00 MXN; US: 1.00 USD — seeds 4.2).
5. Verificación en vivo (regla 8): `SELECT` del goal + destino ENABLED
   antes de dar el alta por buena.

Goals sellados del seed (4.2): MX = `AC - Category Exact - MX` ad group
553629449717842, fallback 10.00 MXN; US = DOS goals scope=campaign: AU2 →
`AU2 - Category Exact - US` y USPerNog → `USPerNog - Category Exact - US`,
fallback 1.00 USD cada uno. A1U fuera.
**RATIFICACIÓN del dueño (2026-08-27) — el seed EJECUTADO fue otro y este
párrafo queda como historia de la decisión 15, no como estado vigente:**
MX = Arras Manual (108, external `97835222467967`, ad group external
`272585315669297`) con default 2.50 MXN (mediana de bids EXACT reales de la
campaña clampeada al techo del goal); US = goals scope=campaign 6/7 sobre
A1U Exact (3909) y AU2 Exact (3926) SIN terna — el destino harvest US y su
fallback quedan como decisión abierta del dueño. USPerNog (3919) estaba
PAUSED al sembrar: descalificada por el propio DoD "destino PAUSED
rechazado". Para familias NUEVAS el fallback se deriva de los bids reales
del destino elegido (regla 3), no de los literales 10.00/1.00 de arriba.

### 11b. Rotación del token estático de escritura (sellado 18)

1. Generar el token nuevo EN EL SERVER (nunca en el repo; `out/` tampoco).
2. Escribirlo en `secrets/` con permisos `0600` (dir `700`, dueño root; el
   mount es `:ro` — ver DEPLOY.md "Qué se monta").
3. Registrarlo con `register_secret` (redacción de logs) y reiniciar la
   app; el endpoint sigue `compare_digest` y **solo header** (una rotación
   jamás habilita query string).
4. Verificar: sin token → 401; con el token nuevo → 404 sobre un
   `queue_id` INEXISTENTE (p. ej. 999999999 — NUNCA un queue_id real: la
   verificación de la rotación no debe mutar nada); el token viejo →
   401. El fallo de lectura del secret es fail-closed (escrituras 503),
   jamás fail-open.

### 11c. Duplicación de caps (sellado 7)

Ver §5.5: duplicación MANUAL cada **48h sanas** (ventana móvil sin
incidentes sin resolver); se ejecuta insertando una `config_version` nueva
con las claves `ads_apply_cap_*` mayores (append-only, `app_admin`) y
verificando en Salud que la fila del día siguiente nace con el cap nuevo.
No existe camino del motor para subir caps (sellado 8).

### 11d. Probe autorizado de formas reales (tarea 2.5, sellado 23)

Herramienta: `tools/smoke_apply.py` (runbook completo en su docstring; esta
sección es su referencia operativa). **La corrida la AUTORIZA el dueño con
una campaña sacrificable y la coordina el lead; JAMÁS se ejecuta "a ver si
funciona"** (la tarea 2.5 entrega la herramienta y sus tests: la corrida
real es un acto del dueño).

**Las dos capas de autorización (fail-closed):**

1. `ORBIT_SMOKE_AUTH`: token EFÍMERO que el dueño setea SOLO para la
   corrida y borra al terminar. **La capa es REAL (CX5 de la cross-review):
   el valor del env se compara con `compare_digest` contra la clave
   `ads_smoke_auth` de la `config_version` VIGENTE** — sembrada con la misma
   ceremonia de admin que la campaña. Cualquier string no-vacío YA NO basta:
   sin clave sembrada o con token distinto → exit != 0 ANTES de abrir
   credenciales o HTTP. Sin el env (o vacío): exit != 0 ANTES de abrir
   cualquier conexión.
2. `--acepto-mutacion-real`: flag explícito. El env solo NO corre nada —
   nada sale por accidente.

**Campaña allowlisted (JAMÁS por flag/env):** la clave
`ads_smoke_campaign_<platform>` en la `config_version` VIGENTE, con el
`external_id` de la campaña sacrificable. Se siembra con ceremonia de admin:

```sql
-- app_admin; OJO: config_version se resuelve por ÚLTIMA fila — copiar los
-- settings vigentes y AGREGAR las claves (sembrar solo las claves apagaría
-- los caps ads_apply_cap_* para las lecturas de ese día).
INSERT INTO config_version (label, settings)
VALUES ('smoke 2.5', '<settings vigentes
  + "ads_smoke_campaign_<platform>": "<external_id>"
  + "ads_smoke_auth": "<token de un uso de esta corrida>">'::jsonb);
```

Quitarlas al cerrar = fila NUEVA de config sin las claves (append-only).

**Corrida (con `ORBIT_DSN_DECIDE` en el entorno — identidad del motor: sus
filas de ledger nacen tipo `probe` auditable, decision_id NULL,
`quota_cobrada=false`). Dos variantes según dónde corra:**

```bash
# Variante HOST/server (repo clone con out/):
set -o pipefail   # si no, el exit code del pipeline es el de tee, no el del tool
export ORBIT_SMOKE_AUTH="<el MISMO token sembrado en ads_smoke_auth>"
python tools/smoke_apply.py --forma todas --platform <platform> \
  --acepto-mutacion-real 2>&1 | tee out/smoke-apply-<fecha>.log
unset ORBIT_SMOKE_AUTH
# '--forma todas' SOLO si UNA campaña allowlisted cubre las cuatro formas;
# si no (p. ej. las de keyword en una campaña y bid_target en otra), correr
# formas por invocación con configs sucesivas (ver variante contenedor).

# Variante CONTENEDOR (post-4.1: el tool NO va en la imagen y el contenedor
# es non-root — /app no es escribible; la 4.3 corrió en el contenedor y esta
# receta endurecida salió del cross-review posterior: esa corrida pasó el
# token por `-e` argv, con el token efímero ya muerto en la config 10).
# TODO se ejecuta desde el host del repo contra goncloud; el token viaja por
# ARCHIVO dentro del contenedor, JAMÁS por argv de docker exec (no queda en
# history ni en ps), y los archivos nacen 600 (umask 077 en AMBOS lados —
# Greptile P1 PR #39: un `cat >` con umask por defecto deja el token 644):
#   0) ssh goncloud 'rm -f /tmp/smoke_token; umask 077; head -c 48
#        /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 32
#        > /tmp/smoke_token'
#      (el `rm -f` previo evita heredar un archivo/symlink 644 anterior —
#      umask solo rige archivos NUEVOS; token efímero SOLO en el host, jamás
#      impreso; sembrarlo en `ads_smoke_auth` leyéndolo del archivo — ver
#      siembra arriba)
#   1) cat tools/smoke_apply.py | ssh goncloud 'docker exec -i orbit-app-1
#        sh -c "cat > /tmp/smoke_apply.py"'
#      ssh goncloud 'docker exec -i orbit-app-1 sh -c "rm -f /tmp/smoke_token;
#        umask 077; cat > /tmp/smoke_token" < /tmp/smoke_token'
#   2) set -o pipefail   # en ESTE shell: el pipe con tee es LOCAL; un
#                        # pipefail dentro del ssh no cubre el `| tee`
#      ssh goncloud 'docker exec orbit-app-1 sh -c
#        "ORBIT_SMOKE_AUTH=\$(cat /tmp/smoke_token) PYTHONPATH=/app python
#        /tmp/smoke_apply.py --forma <X> --platform <platform>
#        --acepto-mutacion-real"' 2>&1 | tee out/smoke-apply-<fecha>.log
#      rc=$?   # capturarlo AQUÍ: el ssh de limpieza del paso 3 lo pisa
#        (stdout = evidencia; la durable es el ledger)
#   3) ssh goncloud 'docker exec orbit-app-1 rm -f /tmp/smoke_apply.py
#        /tmp/smoke_token && rm -f /tmp/smoke_token'   (limpiar el token en
#        AMBOS lados; `&&` para que un fallo del docker exec NO quede tapado
#        por el rm del host; el allowlist de UNA campaña por plataforma y
#        las configs sucesivas A/B: ver OJO al final de esta sección)
#      echo "smoke rc=$rc"   # 0 = neto cero; cualquier otro = NO seguir
# RESIDUAL declarado (bots PR #39): la ruta /tmp/smoke_token es predecible
# y hay una ventana rm→`>` en la que otro proceso con escritura en ese /tmp
# podría colar un symlink. Modelo de amenaza real: en el host solo entra
# root por ssh; en el contenedor corre UN proceso (uid 10001) que ya tiene
# los secrets de Amazon y el DSN — quien pueda escribir ahí no gana nada con
# el token; y el token es de un solo uso, muere con el cierre sin claves.
# mktemp con ruta propagada a cada paso no cambia ese balance.
```

RESIDUAL declarado (visto en 4.3): `config_version` es append-only, así que
el token del smoke queda en **texto plano** en las filas históricas
(`settings.ads_smoke_auth` de las configs de humo: 4/5 del 2.5, 8/9 del
4.3). Está muerto funcionalmente — el tool es fail-closed contra la config
VIGENTE y el cierre sin claves lo desarma — pero cualquiera con lectura a la
base lo ve. Por eso el token es de UN solo uso por corrida y nunca se
reutiliza; no hay borrado (la tabla no admite UPDATE/DELETE).

OJO (medido en 4.3): el allowlist es UNA campaña por plataforma — si las
formas necesitan dos campañas (las de keyword viven en una y el
`bid_target` en otra), se siembran DOS configs sucesivas (A → correr formas
de keyword; B → correr `bid_target`; cierre sin claves), cada una copiando
los settings vigentes.

Cada forma imprime UNA línea JSON de evidencia (saneada por scrub):
request EXACTO, ack (body + headers sin secretos), readback y reversa.
Las cuatro formas (decisión 23): `bid_keyword` (±0.01 con reversa al
ORIGINAL LEÍDO), `bid_target` (idem), `negative` (create+delete neto cero
sobre término basura), `keyword` (create+delete neto cero — el corazón del
harvest; su bid sale de una fuente REAL: el bid LEÍDO de la primera keyword
EXACT de la campaña). `--forma todas` corre las cuatro en orden y SE DETIENE
en la primera que falla (fail-closed). Exit 0 solo si TODO quedó neto cero.

**HIPÓTESIS SIN VERIFICAR (orden explícito del dueño):** los ENUMS y tipos
del REQUEST de mutación JAMÁS corrieron contra la API real — la corrida
autorizada los FIJA. Declaradas en `HIPOTESIS_SHAPES` de la herramienta y
viajan en la evidencia de cada forma: `matchType 'exact'` vs
`'negativeExact'`; `state 'userPaused'/'enabled'`; el bid como string
quantizado a 2 decimales; el campo del id creado en el ack (`keywordId` vs
`negativeKeywordId`); el contenedor del GET de readback
(`'keywords'/'targets'`); el body del DELETE. Si la corrida corrige uno,
se arregla `write.py` y los tests se re-sellan. **Actualización 2026-08-27:
el `state` del PUT ya NO es hipótesis — quedó sellado UPPER
(`PAUSED`/`ENABLED`) por la corrida de reactivación (ver abajo).**

**Cómo se cierra la tarea 2.5 con esta corrida:** (1) verificar exit 0 y
`neto_cero=true` en las cuatro líneas de evidencia + estado final ==
inicial; (2) contra cada ack/readback REAL, confirmar o corregir las
hipótesis de arriba; (3) FINALIZAR los tests de readback de 2.1-2.3 hoy
marcados "pendientes de shape" (§13.2) sellándolos contra los shapes reales
(regla 8); (4) el dueño borra `ORBIT_SMOKE_AUTH` y el admin siembra config
nueva sin las claves de campaña NI `ads_smoke_auth`; (5) evidencia (log +
`SELECT` del ledger probe) al registro de ORBIT 04. El ensayo E2E de 4.3
re-usa esta misma herramienta.

**SHAPES FIJADOS (corrida real 2026-08-26, ledger `apply_attempt` probe ids
1-20, log `out/smoke-apply-20260826.log`; 4/4 formas neto cero; RE-CONFIRMADOS
punta a punta por el ensayo E2E 4.3 del 2026-08-28 — ids 22-29 — contra el
deploy real, mismo resultado 4/4):**

- **Readback por LIST**: el GET directo de entidad sp responde **403**
  (RETIRADO; apply_attempt 4-5) — el único camino de lectura es el POST de
  lista (`/sp/keywords/list` contenedor `keywords`, `/sp/targets/list`
  contenedor `targetingClauses`) con cruce de id. El readback del MOTOR
  (bids/pauses/reversas/reconciliaciones) migró a `list_sellado`
  (`app/apply.py`, `app/apply_cola.py`, `app/apply_harvest.py`);
  `get_sellado` queda SOLO para el PENDIENTE-DE-REGLA-8 de bid sugerido.
- **Contenedor del body**: toda mutación de colección viaja como ÚNICA
  entrada de la lista bajo el contenedor del recurso (`keywords` /
  `targetingClauses` / `negativeKeywords`; apply_attempt 1, 6-7, 13, 18-19).
- **Bid como NÚMERO JSON** quantizado a 2 decimales (string → 400
  "STRING_VALUE is not an expected Json type", apply_attempt 3); el LEDGER
  sigue congelando la intención con el bid string (`_bid_payload`).
- **Enums UPPER**: `matchType` es `EXACT` en keywords y `NEGATIVE_EXACT` en
  negatives; `state` es OBLIGATORIO en los POST (enum [ENABLED, PROPOSED,
  PAUSED], apply_attempt 9). El LIST responde states UPPER
  (`ENABLED/PAUSED/ARCHIVED`, apply_attempt 19-20) — `userPaused` NO existe
  en la RESPUESTA.
- **Delete v3**: el DELETE directo del collection responde **403 SigV4**
  (NO existe, apply_attempt 12); el camino real es `POST
  /sp/{recurso}/delete` con `{"<recurso>IdFilter": {"include": [id]}}` → 207
  (apply_attempt 14 y 17). El "delete" **ARCHIVA**: el item sigue en el
  list con `state=ARCHIVED` — operativamente muerto (la identidad viva lo
  ignora).
- **Ack 207** con `success`/`error` anidados por recurso; el id del objeto
  creado vive en el primer `success` (apply_attempt 13 y 16; ya lo parsea
  `_id_de_ack`).
- **State del PUT de pause/resume — SELLADO 2026-08-27** (corrida de
  reactivación autorizada por el dueño, evidencia
  `out/reactiva-campanas-20260827.log`): el REQUEST exige UPPER
  (`PAUSED`/`ENABLED`; `'paused'` minúscula responde 400 con el enum exacto
  `[ENABLED, PROPOSED, PAUSED]`). La hipótesis vieja `userPaused`/`enabled`
  (`write.py ESTADO_PUT_*`) quedó **refutada** y las constantes corregidas.
  Sellos extra de esa corrida: el **id viaja como STRING** en el body (con
  número JSON: 400 `NUMBER_VALUE can not be converted to a String`) y los
  headers exigen el **vendor v3 EXACTO en `Content-Type` Y `Accept`** (sin
  `Accept`: 415; campañas: `application/vnd.spcampaign.v3+json`). El READBACK
  compara contra el wire verificado del list (`app/apply.py ESTADO_WIRE_*`).

---

## 12. Checklist de cutover ORBIT 05

El flip NO es parte de ORBIT 04 (ORBIT 04 entrega TODO con la escalera en
`shadow`). Prerequisitos sellados: **2 semanas de shadow (~2026-09-07) +
recálculo manual + veto ejecutado por el dueño sobre una fila real (4.3)**.

1. [x] Prerequisito: veto real del dueño sobre una fila shadow registrado
       con su actor (4.3: fila 3 por delegación del dueño actor 'gon' + fila
       4 veto PERSONAL del dueño actor 'gon-personal' 2026-08-28) +
       re-verificación del smoke E2E contra el deploy real (4.3, 4/4 formas
       neto-cero) + recálculo del spot-check (33 decisiones / 0
       divergencias, 2026-08-28: recálculo del IMPLEMENTADOR (GLM, autor
       del motor) + 11 filas re-calculadas por separado por el lead desde
       `bid.py:102-107`, todas coincidentes — la FIRMA DEL DUEÑO es el
       ítem 3 de este checklist y no la sustituye ninguna de las dos).
2. [x] **Runbook del backup pre-cutover ENSAYADO y verificado restaurable**
       (2026-08-28): dump completo + globals + CSV de `ad_entity_state`
       (5,899 filas) + listas de Amazon (keywords/negativeKeywords/targets,
       2 plataformas) en `backups/precutover_orbit04_2026-08-28/` (fuera de
       la rotación) — **VERIFY_OK**: restore real con los 5 conteos
       idénticos a producción (4.4). **OJO (codex 4.4, alta): ese snapshot
       será OBSOLETO el día del flip** (~2026-09-07: la base y las listas
       cambian a diario) — el punto de restauración REAL se toma en el
       ítem 4, el mismo día, con este runbook.
3. [x] **(2026-09-02, ORBIT 05 1.1; (a) adelantado por enmienda literal del dueño, ver la celda) Candado humano pre-flip**: (a) **2 semanas de shadow cumplidas**
       (regla original: shadow desde 2026-08-24 → ~2026-09-07; **sustituida
       por la enmienda literal del dueño de ORBIT 05 1.1**, que adelantó el flip
       al 2026-09-02 renunciando a los días restantes de shadow), (b) **firma del dueño del
       spot-check — CUMPLIDA 2026-08-28** ("spot check confirmado";
       checkpoint humano de 4.4: `out/orbit-04-4-4-cierre-20260828.md` §3.4
       y AppFlowy "ORBIT 04 4.4 — spot-check shadow" — 33 decisiones con
       recálculo del implementador, 0 divergencias, + 11 re-calculadas por
       el lead; de su revisión salieron el techo MX y CORTES 03) y (c) **CORTES 03 mergeada y desplegada — CUMPLIDA 2026-08-29** (umbrales de
       pausa del dueño: ≥100 clics y gasto sin ventas ≥$40 USD en US /
       ≥500 MXN en MX; PR #43 → master `5e5b16b`; deploy con `--build`,
       imagen `a5d5d579`, constantes leídas DENTRO del contenedor =
       100 / 100 / $40 / 500 MXN; ciclos shadow 19/20 sin pauses nuevas y
       156/156 decisiones con `cost_min_usado`; evidencia
       `out/orbit-05-preflight-1-1-20260829.md`). Cumplido 2026-08-28: techo de bids MX del goal 4 corregido
       a 1.00/45.00 MXN (el default 2.50 era un número en USD aplicado a
       pesos). ~~SIN MARCAR hasta el 2026-09-07 por (a) y sólo por (a)~~ (superado por la enmienda de ORBIT 05 1.1)
       (preflight 1.8, 2026-08-29): (b) y (c) están cumplidas y el
       preflight completo (1.1-1.8) está en master, así que lo único que
       mantiene abierto este candado es el calendario de shadow. La firma
       del spot-check ya la dio el dueño; ningún recálculo de la IA la
       sustituye (el implementador es el autor del motor).
4. [x] **(2026-09-02, ORBIT 05 1.2 backup + 1.3 discard) Backup pre-cutover REAL (el mismo día, ANTES del discard) +
       discard masivo de filas shadow:** repetir el runbook del ítem 2 en
       `backups/precutover_orbit05_<fecha>/` con VERIFY_OK de los CUATRO
       artefactos y conteos del día (prerequisito **CUMPLIDO** en preflight
       1.3, PR #48 → master `14ae6c0`: `tools/snapshot_listas.py` aterrizado
       con tests y con corrida real conciliada contra `ad_entity` — en 4.4
       las listas se capturaron inline); solo
       entonces TODA fila shadow pendiente → `discarded` en UNA transacción
       **con `ORBIT_DSN_ADMIN` (rol `app_admin`: el trigger
       `apply_queue_sella_transiciones` RECHAZA el discard de filas shadow
       a `app_decide` — `tests/test_apply_schema.py`)**; conteo
       antes/después concilia (`UPDATE … RETURNING` = filas shadow
       pendientes antes); cero filas shadow no terminales al terminar.
       Orden operativo sellado: **backup real → discard → flip → rampa**.
5. [x] **(2026-09-02, ORBIT 05 1.4) Flip:** modo live por la escalera (decisión humana, config nueva;
       off→shadow→live del diseño v2 adoptado en CONTEXTO).
6. [x] (2026-09-02, ORBIT 05 1.5) Rampa día 1 ya sembrada: 10 bids / 2 pauses / 5 negatives /
       2 harvests por día y plataforma (4.2), fail-closed verificado.
7. [x] (2026-09-02, ORBIT 05 1.5) El live arranca SOLO con decisiones frescas post-flip (ventana
       completa 48h desde cero).
8. [x] (2026-09-03/04, ORBIT 05 2.4) Monitoreo 48h (checklist PR2 del diseño v2: caps bajos día 1,
       monitoreo 48h) + digest por ciclo ejecutor activo.
9. [x] **(2026-09-02, ORBIT 05 2.1) Verificación adversarial TRIPLE (codex+grok+qwen) de las primeras
       decisiones APLICADAS EN VIVO** (ritual sellado en la aprobación del
       plan, AppFlowy 2026-08-24; movido aquí desde el DoD de 4.4 — el
       commit 1e41a1f lo había colado en la tarea de cierre, pero pertenece
       a ORBIT 05: solo tiene sentido con decisiones live reales).
10. [x] (2026-10-01, ORBIT 05 2.5; `docs/evidencia/orbit-05/cierre-2026-10-01.md`) Post-flip: SELECT de la cola (cero shadow pendientes), quota del
       día, `HAY_MODULO_APPLY` con escalera live verificada.

---

## 13. Unknowns declarados (header) y pendientes de este brief

Unknowns del header (los fija la tarea indicada; nadie los "resuelve"
antes):

1. **Endpoint/shape del bid sugerido** — regla 8 en vivo define endpoint,
   cliente y guard (sellado 14). Hasta entonces: sin sugerencia → default.
2. **Shapes de acks** — los fija **2.5** con el probe autorizado (las
   CUATRO formas, incluido keyword create+delete neto cero; procedimiento y
   hipótesis declaradas: §11d); los tests de
   readback de 2.1-2.2 nacen marcados "pendientes de shape" hasta ahí.
3. **Ad groups e ids `ad_entity` reales de las Exact US**
   (post-reactivación) — se verifican POST-sync en 4.2.
4. **Payload de list** — el REQUEST payload exacto de
   `/sp/negativeKeywords/list` no está capturado; el RESPONSE ya está
   verificado en vivo (§6). Lo fija 1.3/2.3 con regla 8.
5. **`NULLS NOT DISTINCT` contra el PG16 del server** — se verifica en
   vivo en 1.2/4.1 antes de confiar el único parcial a esa sintaxis.

Pendientes declarados por este brief (detalle fino DENTRO de lo sellado;
los fija el implementador de la tarea correspondiente):

- **Residual (ADV-04, review adversaria de phase 2):** la reconciliación de
  ledger sin sello cableada en phase 2 cubre SOLO intentos `tipo='normal'`
  de decisions kind `bid`. Las filas **reversa/probe sin sello** (matriz
  §6.1 última fila) NO tienen reconcilador: un crash entre el ledger de una
  reversa y su HTTP queda abierto hasta que el operador lo resuelva contra
  el GET/list correspondiente. Se declara en vez de implementarse a ciegas
  porque cada tipo exige su propio readback y no existe aún un caso real.
- Nombres de columnas no citados por el header (p.ej. el sello
  ack/resultado del ledger): los fija 1.2 sin salirse de §4.
- Si el probe (2.5) consume quota o va exento (§5.3).
- Atribución de `applied_cycle_id` cuando la confirmación llega por
  RECONCILIACIÓN en el ciclo siguiente (§6): el header sella "ciclo
  EJECUTOR" sin cubrir la confirmación tardía; lo fija 2.1/2.3 con test.
- Subir el cap de una fila del día ya nacida: no sellado (§5.5); si la
  operación lo necesita, lo define 4.2 como admin.

Notas de la revisión de Phase 1 (r1 del reviewer; para 2.1/2.3/0003, nadie
las resuelve antes):

- `AdsWriteClient` hereda los métodos de LECTURA del read client (`get`,
  `list_objects`, ...) que ACEPTAN `profile_id` arbitrario: el scope sellado
  a la instancia cubre las 10 mutaciones; el aplicador (2.1) debe pasar el
  MISMO profile del cliente en el re-check GET fresco — o envolverlo en un
  helper de lectura con scope sellado.
- `>= 400` lanza `AdsApiError` con solo status+método+path (redacción del
  read client): el cuerpo del error de Amazon se pierde y el `resultado` del
  ledger (2.1) heredaría esa pérdida; valorar exponer la respuesta o un
  snippet saneado.
- Índices/backstops futuros baratos como 0003: índice `(estado, vence_el)`
  para el barrido FIFO del liberador (irrelevante con los caps del día 1) y
  `UNIQUE (decision_id, seq)` en `apply_attempt` cuidando los probes con
  `decision_id` NULL (el tope-3 es COUNT de la app, sellado 10).
- Un discard bajo `SET ROLE app_admin` (como el flip de ORBIT 05) no está
  ejercitado en los tests DB de 1.2; los grants sí están pineados estáticos.

Declarados SIN fix tras la cross-review del dueño (codex+grok+qwen,
2026-08-26; suscrito por el reviewer — nota, no sello roto):

- Tope-3 check-then-act (qwen): sin UNIQUE `(decision_id, seq)` el COUNT y
  el INSERT no son atómicos entre DOS aplicadores concurrentes; el claim
  del lock serializa la fase de apply POR PLATAFORMA (una decisión, un
  camino, un dueño), así que la carrera requiere romper el claim primero.
  Backstop UNIQUE = candidato 0003 (ya declarado arriba).
- Doble scrub idempotente (qwen): `_snippet_cuerpo` y la excepción aplican
  `scrub()` dos veces; redaction.py asume idempotencia en todos sus usos.
  Blindaje barato pendiente (P2): try/except alrededor del
  `json.loads(scrub(...))` del ack.
- Un 5xx/fallo ambiguo de mutación ABORTA el lote de bids en curso (qwen):
  diseño sellado (§5.3, "no se reintenta") — el ciclo sella degraded y el
  siguiente reconcilia; confirmado deseado. **Cambiado en ARREGLOS 05 A**: el
  fallo remoto de una puja ya no aborta el lote ni la fase (§9.1). Lo que se
  conserva es lo sellado: esa mutación no se reintenta; su fila queda sin
  sello y solo la conciliación la resuelve, leyendo.
