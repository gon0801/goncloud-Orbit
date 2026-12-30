# Seis arreglos del motor de pujas de Amazon

Encargo de David del 2026-12-30. Base: `master` en `66ed88f5`. El motor corre en vivo en `amazon_mx` y `amazon_us` (config_version 84), así que es un cambio con riesgo. Este documento va en su propio PR, sin código. El código sale después de un veredicto escrito sobre este plan.

## Hechos medidos en producción

Solo SELECT, 2026-12-30 entre 20:33 y 20:41 UTC.

| Hecho | Valor |
|---|---|
| `ads_proteccion_venta` | `proteccion_venta_v2` |
| Decisión 2923 (US, grupo 3988) | Ventana hasta 2026-11-11, decidida 11-21. Tuvo 1 pedido el 11-15, visible desde el 11-16. Se bloqueó el 11-23 |
| Decisión 2997 (MX, grupo 329) | Bloqueo confirmado 12-21. Último clic 12-18. Sin reversa |
| Decisión 3004 (mismo grupo y término) | En cola, `pending_veto`, vence 2026-12-31 09:41:03 UTC |
| Cosecha 2311 (grupo 297) | Bloqueo de origen confirmado 09-15 y clics hasta 12-29: el bloqueo ya no actúa |
| Destinos de cosecha vigentes | 2 ternas de plataforma y 6 de grupo, todos ENABLED. Cero excepciones |
| Segmentaciones activas que heredan puja | 5, todas automáticas de MX: 425413 a 425416 y 3860. Sus dos grupos sí tienen puja |
| Referencia de avisos US | Congelada, a más de 2 puntos de la meta aplicada |
| `ad_entity_state` | `CHECK estado_bid_con_moneda`: puja y moneda son nulas juntas o ninguna |
| `apply_queue` | Permite `released -> discarded`. No permite `applying -> discarded` |

**Amazon acepta puja propia en cláusulas automáticas.** La referencia oficial de Sponsored Products v3 documenta `PUT /sp/targets` con `bid` y `expressionType: AUTO`, y la guía de auto targeting dice que esa puja reemplaza la del grupo ([referencia](https://advertising.amazon.com/API/docs/en-us/sponsored-products/3-0/openapi/prod), [guía](https://advertising.amazon.com/API/docs/en-us/guides/sponsored-products/auto-targeting)). El ledger lo confirma: intentos 580, 569, 566 y 565, sobre segmentaciones de campañas AUTO, cerraron `ok` con relectura.

## Reglas comunes

- Una sola migración aditiva de permiso, `0116` (ver «Cambio posterior al veredicto»). Sin cambios de `config_version`, topes, modos ni temporada (`app/optimizer/temporada*`, `politica_temporada.py`, calendario, reducción y regreso).
- `app/optimizer/replay.py` da lo mismo sobre las decisiones guardadas. Ningún punto cambia el formato de `decision.inputs`.
- Ningún archivo pasa de 900 líneas. Los más cercanos: `apply_cola.py` 868, `apply_harvest.py` 856, `apply.py` 843.
- Textos que ve David en `app/etiquetas.py`, en español llano.
- Un PR con seis commits, uno por punto. Orden: 6, 1, 4, 2, 5, 3. El 3 va al final para poder separarlo.

## Punto 1. No bloquear una búsqueda que acaba de vender

**Causa.** `hygiene.decide_hygiene` y `apply_revalidacion.revalida_negative` solo miran la ventana madura, que termina en D-10. Las pausas ya tienen protección (`app/optimizer/proteccion.py`); los bloqueos no.

**Cambio.**
- `windows.py`: una lectura de pedidos por término, del día siguiente al fin de la ventana hasta D-1, con el mismo colapso que `terminos_cortes`. Devuelve `LecturaReciente`, el tipo que ya usa la protección.
- El veredicto sale de `proteccion.evalua` con `episodio=None` y la versión vigente. No hay regla nueva. No se guarda episodio: cuando el pedido entra en la ventana madura, `decide_hygiene` ya impide el bloqueo.
- Al decidir (`cycle_grupos._procesa_grupo`): solo para términos con resultado `negative`. `esperar` o `indeterminada` es un salto con su motivo.
- Al liberar (`revalida_negative`): venta conocida descarta con motivo propio. Dato incompleto devuelve `espera_proteccion`; la fila sigue `released` y se reevalúa en el siguiente ciclo.
- Con la protección apagada o en `v1` se conserva la semántica que esa versión ya tiene para las pausas.

**Nivel de medida.** Pedidos por grupo y término, porque ese es el alcance del bloqueo. Cobertura por mercado y día sobre `search_term_observation`: un grupo sin filas en un día que sí se descargó es cero medido; un día sin ninguna fila del mercado es desconocido.

**Alcance.** La cosecha queda fuera: mueve un término que vende a su palabra exacta, y vender es su condición.

## Punto 2. No mandar una búsqueda a un destino apagado

**Causa.** `harvest_destino.resolver_destino` resuelve identidad y nunca mira el estado. `_continua_job` cierra un job sin retirar el bloqueo de origen si falla el contexto.

**Cambio.**
- `harvest_destino.py`: `destino_encendido(conn, platform, campaign_ext, ad_group_ext)`, cierto solo si campaña y grupo están `ENABLED` en `ad_entity_state`. Fila ausente o estado nulo es falso. `resolver_destino_encendido` es `resolver_destino` más esa pregunta y devuelve `SaltoHarvest("destino_apagado")`. Cubre grupo, excepción y terna en un solo lugar.
- Lo usan `cycle_grupos` al decidir y `revalida_harvest` antes de la cuota. `resolver_destino` queda igual para `tools/harvest_excepcion.py` y para comparar identidad en `_contexto_congelado`.
- `_continua_job`, en fases `pending` y `negative_created`, pregunta `destino_encendido` antes de cualquier POST, también en el camino sin tablas de grupo.

**Job a medias con el destino apagado.**

| Fase | Qué hace |
|---|---|
| `pending`, cola `released` | Descarta con `destino_apagado`. Cero HTTP, cero cuota |
| `pending`, cola `applying` | El POST del bloqueo quedó sin respuesta. Cierra fallido sin enviar nada. Ese estado también aparece si falló la lectura previa y nunca hubo POST. El aviso dice que el bloqueo **pudo** crearse y hay que revisarlo; no afirma que se envió |
| `negative_created`, bloqueo propio | `_reversa_automatica` lo retira y cierra el job. El término vuelve a ser candidato |
| `negative_created`, bloqueo ajeno o incierto | No se borra. Cierra y el aviso dice que ese bloqueo sigue puesto |
| `exact_created` en adelante | La palabra ya existe en el destino. Sigue su verificación normal |

**Cómo se entera David.** `/salud` ya lista los saltos de búsquedas por motivo; `destino_apagado` lleva su texto. Un job a medias usa la alerta de cosecha fallida que ya existe. No hay mensajes nuevos por los saltos.

**Regreso.** El descarte libera la clave. Cuando el destino se enciende, el siguiente ciclo vuelve a proponer el término, con su veto completo.

**Nivel de medida.** Campaña y grupo de destino, porque cualquiera de los dos apaga la palabra. La fuente es el estado sincronizado a diario, la misma del control del origen (`gate_ancestros`). Si David apaga el destino después de la sincronización y antes de la cosecha, el resultado es el mismo que si lo apagara un minuto después de cosechar.

## Punto 3. Bajar la puja de segmentaciones que heredan la del grupo

**Causa.** `cycle_recorrido._SQL_DECISORAS` trae la puja propia. Si es nula, todo cierra en `dato_faltante`.

**Cambio.**
- `_SQL_DECISORAS`: si `s.current_bid` es nula, trae el par puja y moneda del grupo (`sg`). Nunca mezcla puja de uno con moneda de otro. Si el grupo tampoco la tiene, sigue `dato_faltante`. Piso, techo, escalón, enfriamiento y evidencia no cambian. `old_value` queda con la puja que regía, así que `HistoriaBid`, `v_cambio_bid` y `recuperacion` ven un cambio completo.
- `apply_store.py`: la lectura previa al PUT devuelve la puja que rige en Amazon **y si es propia o del grupo**. Ese origen decide si el valor puede guardarse como propio en el cache. Fila encontrada con `bid`: esa. Fila encontrada sin `bid`: `defaultBid` vivo del grupo por `POST /sp/adGroups/list`. Fila no encontrada: nada, y cierra `sin_respuesta`. No hace falta marcar la decisión como heredada: la comparación de siempre contra `old_value` sirve en los dos casos.
- La relectura posterior al PUT solo acepta la puja propia. Si la segmentación sigue sin puja propia, no quedó aplicada.
- `_actualiza_cache` escribe también la moneda cuando falta, con la moneda de la plataforma. **Sin esto el CHECK rechaza el sello después de que Amazon ya aplicó el cambio, y la fase completa se cae.**
- Si la puja del grupo cambió, el cierre es `bid_cambiado_fuera` y no se escribe ese valor como puja propia en el cache. Si David puso una propia distinta, el cache sí lleva la propia.
- `apply_reconcilia.py` distingue «fila no encontrada» de «sin puja propia». Lo segundo prueba que el PUT no se aplicó: sella y registra `perdida`, también con efecto de temporada abierto. Hoy ese caso quedaría abierto para siempre.
- La regla es la de siempre, así que con la puja heredada el motor también podrá **subir** esas cinco cuando la evidencia lo pida, con los mismos límites. El PR del código lo dice.
- El PUT sale solo por `actualizar_bid_target` o `actualizar_bid_keyword`. Nada escribe en el grupo.

**Reversa y regreso.** Restauran la puja que regía antes del cambio, leída en Amazon justo antes del PUT, **como puja propia**. La segmentación no vuelve a heredar: si después David cambia la puja del grupo, esa segmentación no lo sigue.

**Temporada.** No se toca su código. Las cinco dejan de cerrar en `bid_heredado` y entran a la baja del 1 de enero con las demás. Efecto aceptado por David.

**Pantallas.** Mientras heredan, la puja se sigue mostrando vacía, como hoy. Tras el primer cambio muestran la propia. El implementador comprueba que el conteo «grupo» de `dashboard_temporada._SQL_ESTADO_BAJA_KEYWORDS` siga siendo cierto con las cinco y, si su texto dice que no se tocan, lo reporta antes de cambiarlo.

## Punto 4. No volver a bloquear lo ya bloqueado

**Causa.** Al decidir no se mira si el bloqueo ya existe. Al aplicar, `_ejecuta_negative` lo descubre después de cobrar cuota y cierra `failed`.

**Cambio.**
- Al decidir: una lectura por mercado de los bloqueos confirmados (`negative`, y `harvest` por su bloqueo de origen) sin reversa `ok`. Un término `negative` en ese conjunto se salta con `ya_bloqueado`, salvo que tenga actividad posterior.
- **Actividad posterior:** un día con clics, posterior al día siguiente de la confirmación y dentro de la ventana madura. El día de margen cubre la diferencia entre UTC y la hora del mercado.
- **Si David quitó el bloqueo a mano:** el término vuelve a ser candidato cuando los clics nuevos maduran, unos 10 días después, y con sus 48 horas de veto. Si lo quitó con la reversa de Orbit, sale del conjunto de inmediato, como hoy.
- Al liberar: la rama `negative` de `_revalida` lee la lista del grupo en Amazon antes de la cuota. Si el bloqueo exacto ya vive, descarta con `ya_bloqueado`. Es un descarte, no un fallo: no cuenta en `fallidas` ni dispara el aviso.
- `_ejecuta_negative` conserva su lectura inmediata antes del POST, que da la evidencia de ausencia. Son dos lecturas por bloqueo; ha habido ocho filas de bloqueo en toda la historia.

**Decisión 3004.** Se resuelve sola: con el código viejo cierra `failed`, con el nuevo cierra `ya_bloqueado`. No se toca a mano.

## Punto 5. Los cortes vencidos salen en el siguiente horario del día

**Causa.** El veto vence segundos después de la hora a la que arranca el ciclo del día. `_plan_de_hoy` no abre nada más ese día porque el origen ya está completo.

**Cambio.** `_plan_de_hoy` recibe la hora, no solo el día, y abre un ejecutor ligado al origen de hoy también cuando existe en ese mercado una fila `live`:
- `pending_veto` con `vence_el <= ahora`, o
- `released` sin ninguna fila en `decision_sin_aplicar`. Es la que un ejecutor soltó y no alcanzó a revisar.

Una fila que espera a propósito (protección, meta, cuota o lectura fallida) siempre deja su registro en `decision_sin_aplicar`, así que no abre nada y espera al ciclo del día siguiente, como hoy.

**Por qué no repite efectos.** El ejecutor es el que ya existe. No decide. `bids_recuperables` y `hay_evaluaciones_a_aplicar` solo devuelven lo que no tiene desenlace, `encola_cortes` no repite una decisión encolada, y las reactivaciones no reenvían las confirmadas y respetan el tope de intentos. El veto no se acorta: la condición es la misma de `_SQL_VENCIDAS`.

## Punto 6. La referencia de los avisos de meta debe avanzar

**Causa.** `aebac7fa` apagó el digest del ciclo sano y metió el avance de la referencia dentro del envío.

**Significado.** La referencia es la última meta que quedó a la vista de David por el canal que tocaba.

| Ciclo | Canal | Referencia |
|---|---|---|
| Sano, cambio de 1 punto o más, o primera vez | Orbit | Avanza |
| Sano, cambio menor a 1 punto | Orbit | Se queda |
| Con alerta y mensaje enviado | Telegram | Avanza con el mismo umbral |
| Con alerta y mensaje fallido | Ninguno | Se queda |
| Sin meta calculada | Ninguno | Se queda |

**Cambio.** `_fase_notifica` llama siempre a `notifica_digest`, que ya devuelve cierto sin enviar cuando no hace falta alerta, y avanza si no falló. El latido sigue solo cuando se envía. Se quita una rama. No cambia ningún mensaje, ni la meta, ni las pujas.

`test_meli_ads_ciclo.py::test_ciclo_margen_s4_ignora_legado_s3_y_rechaza_ultima_s4_incompleta` ejercita la lectura de márgenes y no pasa por la referencia. El implementador confirma la causa en la base y la anota en el issue #964. Solo se arregla aquí si resulta ser la misma.

## Matriz de fallos

Convenciones: «global» es 401/403 o identidad rechazada; detiene la fase sin marcar nada como perdido. «Transitorio» es timeout, red, 429 o 5xx.

| Frontera | Transitorio | Global | Vacía o incompleta | Pieza vecina apagada | Reinicio, cierre del día o cambio de modo |
|---|---|---|---|---|---|
| 1. Lectura de ventas recientes (base) | Error de base: aborta antes de comprometer, como hoy | No aplica | Día sin descargar o pedidos nulos: no bloquea. Decidir salta; liberar espera | Descarga de búsquedas caída: todos los bloqueos esperan. Protección apagada: conducta anterior y ninguna fila queda esperando por ella | La fila sigue `released` y se reevalúa. Fuera de `live` se descarta con `modo_no_live` |
| 2. Estado del destino (base) | Igual que arriba | No aplica | Sin fila o estado nulo: cuenta como apagado | Sincronización atrasada: usa el último estado; las guardas del ciclo ya frenan si es vieja | Descarte antes de la cuota. El job a medias sigue su tabla por fase |
| 2. Retiro del bloqueo propio (Amazon) | Lectura fallida: el job queda en su fase y se retoma. DELETE sin respuesta: el job se cierra o se retoma según lo que ya hace `_reversa_automatica`, siempre con aviso | Cierra el job con `reversa_rechazo_de_identidad`, avisa y detiene | Lista incompleta: no borra nada | No aplica | Se retoma desde `negative_created`; un bloqueo ya retirado no se borra otra vez |
| 3. Lectura previa de segmentación y grupo (Amazon) | `sin_respuesta`, cero PUT. 429 corta el lote, como hoy | Detiene | Segmentación no encontrada, grupo no encontrado o sin `defaultBid`: `sin_respuesta` | Puja del grupo desconocida al decidir: `dato_faltante` | Antes del PUT no queda nada abierto |
| 3. PUT de la puja | Intento sin sello. La conciliación lee y nunca reenvía | Sella el intento, registra y detiene | Relectura sin puja propia: `fallo:readback_sin_bid` | No aplica | Conciliación: puja nueva propia confirma; sin puja propia cierra `perdida`; no encontrada espera |
| 3. Guardado en cache | Error de base: aborta | No aplica | Moneda nula: la completa | No aplica | El sello y el cache van en la misma transacción |
| 4. Bloqueos confirmados (base) | Aborta | No aplica | Sin confirmación: sigue siendo candidato y lo frena la lectura en Amazon | Descarga de búsquedas caída: sin clics nuevos se considera bloqueado | Sin estado propio: se calcula en cada ciclo |
| 4. Lista de bloqueos antes de la cuota (Amazon) | `sin_respuesta`; la fila sigue `released` | Detiene | Lista incompleta: igual que transitorio | No aplica | Si aparece entre esta lectura y el POST, `_ejecuta_negative` la detecta y no envía |
| 5. Plan del día (base) | El horario falla y el siguiente lo reintenta | No aplica | Sin ciclo hoy: abre un ciclo normal | Escalera fuera de `live`: no abre ejecutor | Ejecutor caído: la fila queda `pending_veto` vencida o `released` sin registro, y el siguiente horario abre otro. Tras las 16:40 la atiende el ciclo del día siguiente |
| 6. Envío del digest (Telegram) | La referencia se queda y la nota lo dice | Igual | No aplica | Canal apagado: avanza, el dato está en Orbit | El valor vive en las notas del ciclo; si el ciclo muere, rige el anterior |

## Pruebas

Cada prueba falla antes del cambio y pasa después, y se pega la salida de las dos corridas. PostgreSQL de prueba y Amazon simulado con `httpx.MockTransport`. La función de entrada es `app.cycle.atender_plataforma` salvo donde se indica.

| Punto | Caso | Comprobación |
|---|---|---|
| 1 | Datos de la decisión 2923, con el pedido del 11-15 | Cero decisiones `negative`; motivo de venta reciente en las notas |
| 1 | Pedido que aparece durante el veto | Fila descartada con su motivo, cero POST, cero cuota |
| 1 | D-1 sin descargar al liberar; al día siguiente llega sin pedidos | Primero espera sin POST; después se aplica una vez |
| 1 | Cero pedidos con cobertura completa | El bloqueo sale igual que hoy |
| 2 | Campaña apagada, grupo apagado y estado ausente, en grupo, excepción y terna | Nueve casos: cero POST, cero cuota, motivo visible |
| 2 | Destino apagado durante el veto; luego se enciende | Descarta y después vuelve a proponer |
| 2 | Job en cada fase de la tabla con el destino apagado | El bloqueo propio se retira; el ajeno no se borra; el aviso dice la verdad |
| 2 | 5xx al leer durante el retiro | El job sigue vivo y la siguiente corrida lo termina |
| 3 | Segmentación heredada con evidencia para bajar | Un PUT a `/sp/targets` con su id; cero PUT al grupo; cache con puja y moneda; `v_cambio_bid` con antes y después |
| 3 | Puja del grupo cambiada antes de aplicar; puja propia puesta por el dueño | Cero PUT, `bid_cambiado_fuera`; el cache no toma la del grupo |
| 3 | 429, 5xx, 403 y lista vacía al leer el grupo | `sin_respuesta` o fase detenida; cero PUT |
| 3 | PUT sin respuesta y Amazon sin puja propia, con y sin efecto de temporada | La conciliación cierra `perdida`, sin reenviar |
| 3 | Reversa por `app.apply.reversa_manual` | Vuelve a la puja que regía, como propia |
| 3 | Grupo sin puja | `dato_faltante` |
| 4 | Datos de 2997 y 3004 | No se propone; la fila en cola se descarta con `ya_bloqueado`, sin cuota ni aviso |
| 4 | Bloqueo quitado a mano con clics nuevos, antes y después de madurar | Primero salta, después es candidato |
| 4 | Reversa hecha por Orbit | Candidato de inmediato |
| 5 | Corte que vence segundos después del ciclo de las 09:40 | El horario de las 10:40 abre un ejecutor, aplica y no crea decisiones ni mueve pujas; a las 13:40 no abre nada |
| 5 | El mismo horario con un origen que tiene reactivaciones ya confirmadas | Cero PUT de reactivación |
| 5 | Veto a un segundo de vencer | No abre nada |
| 5 | Fila esperando por protección, meta o cuota | Ningún ejecutor en los tres horarios; la tabla de ciclos no crece |
| 5 | Ejecutor que muere tras soltar la fila | El siguiente horario la termina, con un solo POST en total |
| 6 | `test_ancla_ultimo_avisado_se_lee_y_persiste`, sin tocarla | Pasa |
| 6 | Alerta con envío fallido; alerta enviada; ciclo sano | Se queda; avanza; avanza sin mensaje |
| Todos | `tests` de replay | Iguales |

Batería afectada completa. Una falla previa se demuestra corriendo la misma prueba en `66ed88f5`.

## Comparación con datos reales antes de integrar

Contenedor temporal en `goncloud` con el código nuevo y otro con el de `master`, los dos con el DSN de solo lectura y el mismo reloj. Se ejecuta la fase de lecturas y decisión de MX y US, sin escribir y sin cliente de Amazon. En el PR se pega la diferencia saneada: ids internos, motivos y conteos. El repo es público, así que los términos, pujas e importes reales no se publican.

Solo pueden cambiar las cinco segmentaciones del punto 3, términos con venta reciente, términos ya bloqueados y destinos apagados. Cualquier otra diferencia detiene la integración.

## Despliegue

1. `tools/despliegue/desplegar.sh --ensayo`, `desplegar.sh` y `checklist.sh` con `MOTOR_SHA`, según `docs/DEPLOY.md`.
2. Antes del 2026-12-31 22:00 UTC, o después de comprobar los dos ciclos del 2027-01-01 en `done`. En medio no se despliega ni se reinicia `orbit-app-1`.
3. Fuera de las ventanas UTC 05:00-07:05, 08:05-08:35, 09:00-10:55, 11:25-11:50, 12:10-13:20, 13:30-14:15, 16:00-17:00 y 17:30-17:45.
4. Comprobación: SHA, bitácora sin errores nuevos y primer ciclo real de MX y US en `done`, con `v_decision_huerfana` sin huérfanas, nada en `applying` y ningún intento sin sellar.
5. Vuelta atrás: `desplegar.sh` con el SHA anterior. El permiso de `0116` es aditivo y se conserva: el código anterior no lo usa. Una puja propia ya puesta por el punto 3 se conserva y el código anterior la maneja como cualquier otra.

## Fuera de alcance

- Reintento de un bloqueo cuyo POST quedó sin respuesta, cuando en medio entra una venta. Necesita dos fallos encadenados. Va al issue de seguimiento.
- Un job en `negative_created` cuyo destino fue reasignado (`destino_desincronizado`) deja puesto el bloqueo de origen. Ya pasa hoy y necesita dos sucesos encadenados. Va al issue de seguimiento.
- Un bloqueo que sigue vivo en Amazon y aun así recibe clics maduros puede proponerse y descartarse varias veces. No gasta cuota ni envía nada. Va al issue de seguimiento.
- Leer el estado del destino en vivo en Amazon. La razón está en el punto 2.

## Veredicto del plan

**Aprobado** el 2026-12-30 por Opus, en sesión propia, sobre `5ea72b4f` (revisión `36dfbc49`). Cero P0/P1 y sin cambios pedidos. El texto completo está en el [PR #969](https://github.com/gon0801/goncloud-Orbit/pull/969). Sus seis notas P2 quedaron así: las notas 2, 3, 4 y 6 están incorporadas arriba; las notas 1 y 5 van al issue de seguimiento.

## Cambio posterior al veredicto

Anotado el 2026-12-30, al implementar el punto 3. El veredicto de arriba se dio sobre el plan sin migraciones y no la revisó.

El punto 3 pide que el cache escriba la moneda cuando falta. El rol que aplica en vivo, `app_decide`, solo tenía `UPDATE (current_bid, status, synced_at)` sobre `ad_entity_state` (`0002`), así que el sello habría fallado después de que Amazon aplicara el cambio. `0116_apply_bid_currency.sql` añade `GRANT UPDATE (bid_currency)` sobre esa tabla a `app_decide` y nada más. `desplegar.sh` la aplica antes que el código. Decisión del coordinador (opción A).
