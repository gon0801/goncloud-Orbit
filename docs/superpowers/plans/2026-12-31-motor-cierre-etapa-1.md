# Motor de pujas, etapa 1: ocho detalles de funcionamiento

Encargo de David del 2026-12-30 (`motor-cierre-construccion.md`). Base: `master` en `93e32180`. El motor corre en vivo en `amazon_mx` y `amazon_us` (config_version 84): es un cambio con riesgo. Este documento va en su PR, sin código. El código sale tras un veredicto escrito sobre el plan.

**Hora límite:** desplegado y comprobado antes del 2026-12-31 22:00 UTC. Si no, el 1 de enero después de que cierren bien los dos ciclos.

## Hechos medidos en producción

Solo SELECT, 2026-12-31 01:24 UTC.

| Hecho | Valor |
|---|---|
| Intentos de puja en el ledger | 522 `ok` y 11 reversas `ok`. Cero sin sello, cero divergencias, cero `readback_sin_bid`: no hay datos que reparar |
| Jobs de cosecha abiertos | Cero |
| Pausas en cola sin terminar | Cero |
| Reporte de productos | Corre a las 08:10 UTC y cubre D-31..D-1. El ciclo sale 09:40 (US) y 09:41 (MX) |

Los ocho hechos del encargo se comprobaron en el código y se sostienen.

## Reglas comunes

- Sin migraciones ni `GRANT` nuevos. Sin cambios de `config_version`, topes, modos, calendario, reducción ni regreso de temporada. `decision.inputs` no cambia de formato.
- Un PR de código con un commit por punto, en este orden: 8, 7, 5, 4, 3, 1, 2, 6. El 1 va antes del 2 porque el 2 deja intentos que el 1 garantiza cerrar.
- Ningún archivo pasa de 900 líneas. `app/etiquetas.py` ya tiene 1195 en la base; el punto 4 le suma unas 4.

## Punto 1. Una hoja ausente deja de esperar para siempre

**Hecho.** `app/apply_reconcilia.py:228-236`: si el LIST no trae la hoja, el intento sin sello no escribe nada. `_SQL_HOJAS_BID_PENDIENTE` (`app/apply_cuota.py:648`) sigue bloqueando la hoja. La ruta de sellados `fallo:readback_ambiguo` (`:110-116`) tiene el mismo hueco, y un intento sin sello llega a ella cuando una lectura falla. Además, `_fila_de_readback` (`app/apply_store.py:476-498`) devuelve «no está» cuando agota las 20 páginas con `nextToken` pendiente.

**Cambio.** Las dos rutas tienen una sola rama: **la lectura completa no muestra la puja** (falta la hoja o falta su `bid`). Sustituye al `if fila:` de hoy.
- `apply_store._fila_de_readback` recibe `exige_completa: bool = False`. Con `True`, agotar las páginas lanza `AdsApiError`. Solo la conciliación lo pide.
- `apply_reconcilia._anota_sin_puja(conn, aplicador, decision_id, id_sin_sello=None)`: en una sola `tx_durable` comprueba el dueño (`exige_dueno`), inserta una fila `probe` con `{"ciclo": <ciclo ejecutor>}`, la sella `ok:sin_puja_visible` y cuenta los ciclos distintos con ese sello para la decisión.
- Con `CICLOS_SIN_PUJA = 3`: sella el intento normal abierto como `fallo:readback_sin_bid` (si lo hay) y registra `perdida`. La hoja queda libre y el efecto de temporada, si lo hay, se cierra `sin_aplicar`.

**Cuándo ocurre cada lectura.** El conteo es **por ejecutor** (cada uno abre su ciclo). El optimizador corre a las 09:40, 10:40, 13:40 y 16:40 UTC (MX un minuto después), y `_plan_de_hoy` abre un ejecutor mientras la decisión siga huérfana. Un envío de las 09:40 puede sumar sus tres lecturas a las 10:40, 13:40 y 16:40 del mismo día.

**Dónde se cuenta.** En el ledger ya existente (`probe` es un tipo válido desde `0002` y la ruta ambigua ya inserta filas así). El tope de 150 (`apply_cuota.py:226-231`) y el de 3 intentos (`apply_store.py:61`) cuentan solo `normal`; las reversas leen solo `reversa`.

**Muerte del proceso entre lectura y sello.** La fila `probe`, su sello y el cierre van en la misma transacción: no queda nada a medias. El siguiente ejecutor vuelve a leer y cuenta desde lo guardado.

**Completa contra incompleta.** Cuenta una respuesta válida que trae la hoja, o cuya última página no trae `nextToken`. Timeout, 429, 5xx, JSON ilegible, contenedor ausente y paginación agotada lanzan `AdsApiError` y no suman. Una lectura que muestra una puja resuelve el intento en el acto.

**Nunca un segundo PUT del mismo intento.** La conciliación solo lee. `_guarda_de_datos` (`apply.py:611-615`) devuelve `ya_intentada` para toda decisión con un intento `normal`. Tras el cierre, la hoja puede recibir una decisión **nueva** con datos nuevos, y su lectura previa al PUT no envía nada si la hoja sigue ausente.

**Aceptación y pruebas** (`app.cycle.atender_plataforma`, Amazon simulado):
- PUT sin respuesta y hoja fuera del LIST: las lecturas 1 y 2 siguen pendientes, la 3 registra `perdida`; después la hoja se puede decidir. Un PUT en total. Con y sin efecto de temporada abierto.
- Lo mismo con las tres lecturas en los horarios 10:40, 13:40 y 16:40 del mismo día.
- Con 5xx o paginación agotada: no suma, sigue pendiente.
- Lectura fallida seguida de tres sin puja (ruta ambigua): cierra.
- Dos lecturas sin la hoja y en la tercera aparece con la puja enviada: confirma.
- Muerte dentro de la transacción del cierre: nada escrito; el ejecutor siguiente lo cierra.

## Punto 2. La puja recién creada que la relectura aún no muestra

**Hecho.** `app/apply.py:694-710`: sin `bid` en la relectura, el intento se sella `fallo:readback_sin_bid` con `verify_ok` falso. Orbit pierde el rastro de su propio envío: la decisión queda como no aplicada, y al ciclo siguiente la puja viva puede leerse como `bid_cambiado_fuera` (`apply.py:477-483`), excluir la hoja del episodio (`temporada_io.excluye_mano_del_aplicador`) y no recuperar su nivel al salir.

**Cambio.** En `_ejecuta_mutacion`, si `bid_leido is None`, devuelve `"incierta"` sin sellar, como ya hace cuando la relectura falla (`:693`) y como ya hace la reversa (`test_arreglos05_b_el_regreso_con_readback_sin_bid_se_resuelve_leyendo`). Se borran la rama `fallo:readback_sin_bid` del envío y la condición `if bid_leido is not None` del cache.

**Con qué dato se reconoce como propia.** Con el intento abierto en `apply_attempt` y `decision.new_value`. El ejecutor del horario siguiente concilia **antes de aplicar**:

| Amazon muestra | Resultado (`apply_reconcilia.py:228-250`) |
|---|---|
| La puja enviada | `ok:reconciliado`: es de Orbit. Confirma, guarda el cache, el efecto de temporada queda `confirmado`, sin exclusión y sin PUT |
| Otro valor | `fallo:divergencia_readback`: la puso el dueño. En temporada se excluye la hoja, como hoy |
| Sin puja propia u hoja ausente | Sigue pendiente; a la tercera lectura completa, `perdida` (punto 1) |

Vale dentro y fuera de temporada. Calendario, reducción y regreso no cambian.

**Consecuencias.** La decisión queda sin desenlace hasta que se concilie: `v_decision_huerfana` la lista, igual que hoy con un 5xx. Cuenta en `bids_inciertos`, que ya marca el ciclo con alerta. Además, **una puja sin confirmar descarta los ajustes de ubicación pendientes de ese mercado en ese ciclo** (`pujas_completas` falso en `cycle_apply.py:705-706`; `apply_ubicacion.py:405-407`, motivo `pujas_pendientes`), y el ejecutor posterior no los retoma. Se queda así: es la regla que ya vale para un 5xx y, con la puja en duda, es lo prudente.

**Aceptación y pruebas** (`atender_plataforma`): hoja heredada cuya relectura no trae `bid` y el ejecutor del mismo día (10:40) sí la trae: un PUT, `ok:reconciliado`, cache con puja y moneda; en temporada, efecto `confirmado` y cero exclusiones. Misma secuencia con un valor distinto del dueño: exclusión y cero PUT. Puja sin confirmar con un ajuste de ubicación pendiente: se descarta con `pujas_pendientes`. Se actualizan `tests/test_apply.py:1560` (relectura de otra entidad), que hoy espera el sello inmediato, y `tests/test_motor_seis_arreglos.py:1277` (`test_p3_put_sin_respuesta_y_sin_puja_propia_cierra_perdida`), que cierra `perdida` en la primera lectura: ahora son tres.

## Punto 3. Un 429 del grupo no corta el lote

**Hecho.** `app/apply.py:439-461` trata igual el 429 de la ruta de hojas y el de `/sp/adGroups/list`, que solo llama `_bid_vigente` para hojas sin puja propia (`apply_store.py:526-535`).

**Cambio.** `_bid_vigente` recibe `grupo_limitado: bool` y lanza `GrupoLimitado` (excepción propia, no `AdsApiError`) cuando la hoja hereda y esa ruta ya dio 429, o lo da ahora. `aplica_bids` la atrapa: registra `sin_respuesta` con `{"http": "429", "ruta": "grupo"}`, recuerda el límite y sigue. No se vuelve a llamar la ruta del grupo en ese lote. El corte por 429 de la ruta de hojas no cambia.

**Pruebas** (`atender_plataforma`): lote con heredadas y propias, 429 en el grupo: las propias salen, las heredadas quedan `sin_respuesta`, una sola llamada efectiva a la ruta de grupos. 429 en hojas: corta como hoy (prueba existente).

## Punto 4. El aviso de destino apagado dice lo que consta

**Hecho.** `app/apply_harvest.py:803-808` usa «pudo crearse» para toda fase `pending`, aunque no se haya mandado nada, y «no consta» para `negative_creada='incierta'`.

**Cambio en `_cierra_destino_apagado`:**

| Caso | Texto |
|---|---|
| `negative_creada is True` | Reversa, como hoy |
| `negative_creada == "incierta"` | «pudo crearse: revísalo» |
| `pending` con intento del bloqueo sin sello (`intento_normal_abierto`) | «pudo crearse: revísalo» |
| `pending` sin intento abierto (nunca se mandó, o Amazon lo rechazó) | Nuevo: «No se envió nada más. Orbit no creó ningún bloqueo de la búsqueda en su grupo de origen.» |
| `negative_creada is False` (ya existía) | «sigue puesto», como hoy |

**Pruebas** (`atender_plataforma`): POST sin respuesta (existente: «pudo crearse»); lectura previa fallida sin POST y POST rechazado con 403: texto nuevo; adoptado `incierta`: «pudo crearse».

## Punto 5. Tarjeta de temporada

**Hecho.** `app/dashboard_temporada.py:309-311`: «Sin tocar: N. M usan el bid de su grupo.» se lee como la razón de no tocarlas.

**Cambio.** «Sin tocar: N.» y, si M > 0, « De ellas, M usan la puja de su grupo; Orbit también puede ajustarlas.» (singular: «1 usa», «ajustarla»). El SQL no cambia.

**Prueba.** `GET /api/dashboard/settings`: se actualiza `tests/test_temporada01_a.py:720`.

## Punto 6. La ventana reciente exige cobertura

**Hecho.** `app/productos_io.py:308-309` toma las fechas recientes con fila e ignora las que no tienen ninguna. `_actividad` (`:640-658`) sí exige fila o cobertura en la ventana madura. `_SQL_COBERTURA` solo se pide para el rango maduro (`:275-283`).

**Cambio.**
- La consulta de cobertura usa como tope `ventana_reciente.hasta_exclusivo`.
- `_recientes_sin_medir` recibe `cubiertas` y también devuelve cada fecha de `[D-30, D-1]` sin fila ni corrida que la cubra. Sin exigir madurez de 30 días: en la ventana reciente nunca se cumpliría.
- El motivo sigue siendo `venta_reciente_sin_medir`; su texto pasa a «un día reciente sin dato completo del reporte: la pausa espera» (`etiquetas.py:967`, `optimizer/productos.py:146`) y se ajusta la frase de `docs/CONTEXTO.md:129`.

**Espera y reevaluación.** Al decidir no se propone la pausa. Al liberar, la fila se descarta sin PUT ni cuota (conducta que ya tiene este motivo) y el ciclo la vuelve a proponer, con su veto completo, cuando haya cobertura. Nada queda atorado: el estado se recalcula en cada lectura.

**Nivel de medida.** Mercado y día, porque el reporte se descarga así. Un día cubierto sin filas del producto es cero medido.

**Pruebas** (`corre_ciclo` y `apply_cola.libera_vencidos`, en `tests/test_apply_producto.py`): ingesta caída 48 h: cero decisiones `pause`; fila en cola: descartada, cero PUT, cero cuota; con cobertura completa: la pausa sale como hoy.

## Punto 7. La espera por protección se ve

**Hecho.** `app/cycle_apply.py:655-664` no copia `res_cola.espera_proteccion` (`apply_cola.py:865`).

**Cambio.** Una clave en `notes.apply.cortes_liberados`. Sin mensajes nuevos.

**Prueba** (`atender_plataforma`): un corte que espera por protección deja `espera_proteccion: 1`. Los goldens ganan esa clave en 0 y ninguna otra diferencia.

## Punto 8. Pruebas que caducan por fecha

**Hecho.** Hoy fallan las dos en la base:

```text
test_goldens_ciclo_e1: live_fake.cuotas[0].quota_date: '2026-12-15' != '2026-12-31'
                       temporada_con_cerca.cuotas[0].quota_date: igual
test_productos_sin_clics_api_forma_y_422: assert [] == [1]
2 failed
```

El golden guarda el día real de la cuota, que la base exige que sea hoy. La prueba de productos siembra en torno a `tp.HOY` (2026-10-09) y el endpoint usa el reloj real.

**Cambio.** `_snapshot` escribe `<hoy_utc>` solo si `quota_date` es el día UTC de la base; otra fecha se guarda literal y sigue fallando. La prueba de API fija `app.api_dashboard._hoy_pantalla` en `tp.HOY`. Ninguna aserción se quita.

## Permisos (`app_decide`)

| SQL nuevo o cambiado | Necesita | Lo tiene |
|---|---|---|
| Punto 1: `INSERT` de `probe` | `INSERT` en `apply_attempt` | `0002` |
| Punto 1: sello | `UPDATE (ack, resultado, finished_at)` | `0002` |
| Punto 1: conteo de ausencias | `SELECT` en `apply_attempt` | `0002` |
| Punto 1: `perdida` y cierre de temporada | `INSERT` en `decision_sin_aplicar`, `UPDATE (cerrado_el, desenlace)` en `temporada_efecto` | `0044`, `0093` |
| Punto 4: intento abierto (consulta existente) | `SELECT` | `0002` |
| Punto 6: cobertura con otro rango | mismo SQL | sin cambio |

Las pruebas de los puntos 1 y 6 corren con `SET ROLE app_decide`.

## Matriz de fallos

«Global» es 401/403 o identidad rechazada: detiene la fase sin marcar nada como perdido. «Transitorio» es timeout, red, 429 o 5xx.

| Frontera y nivel | Transitorio | Global | Vacía o incompleta | Pieza vecina apagada | Reinicio, cierre del día, cambio de modo | Prueba |
|---|---|---|---|---|---|---|
| PUT de hoja. Por intento | Sin sello; se concilia leyendo, sin reenviar. 4xx con cuerpo: rechazada, como hoy | Sella el fallo y detiene | Ack sin relectura de puja: queda abierto (punto 2) | Ancestro apagado: se aplica la regla existente de `gate_ancestros` | Intento durable antes del HTTP; nunca sale otro PUT | 1, 2 |
| LIST de hojas. Por intento y ejecutor | Antes del PUT: `sin_respuesta`; 429 corta el lote. Al conciliar: no suma ausencia | Detiene | Sin hoja o sin `bid`: suma una lectura sin puja, hacen falta 3 ejecutores. Paginación agotada o ilegible: no suma | Fuera de `live` no se concilia bids; el intento espera y la hoja sigue bloqueada sin enviar nada | El conteo se lee del ledger | 1 |
| LIST de grupos. Por lote | Solo las heredadas quedan `sin_respuesta` (429 o fallo) | Detiene | Grupo ausente o sin `defaultBid`: `sin_respuesta` de esa hoja | No aplica | El límite vive solo en el lote; el siguiente ciclo reintenta | 3 |
| Bloqueo negativo. Por job | Sin cambios de envío: el job queda en su fase | Detiene, como hoy | Sin cambios | Destino apagado: cierra sin mandar y el texto sale de lo registrado | El intento durable dice si pudo salir | 4 |
| Reporte de productos. Mercado y día | Ingesta caída: la fecha queda sin cobertura y la pausa espera | Igual: sin cobertura, espera | Corrida sin `cobertura_integra` o no `written`: no cubre | Cron apagado: todas las pausas de producto esperan; las pujas y los demás cortes siguen | Se recalcula en cada lectura; antes de las 08:10 falta D-1 y espera | 6 |
| Base de datos. Por transacción | Aborta como hoy; lo no confirmado no existe | No aplica | Sin filas de `probe`: cuenta cero | No aplica | Cierre del punto 1 atómico; cambio de dueño del candado: no escribe | 1 |

## Efecto sobre la entrada de temporada baja (2027-01-01, 09:40/09:41 UTC)

**No cambia:** qué hojas se deciden, cuánto bajan, el orden, los topes, el calendario ni el regreso. La fase de decisión de pujas no se toca.

**Cambia al aplicar las cerca de 400 pujas:**
- Un 429 al leer grupos deja pendientes solo las heredadas; antes cortaba las que faltaban.
- Una heredada cuya relectura no traiga puja queda sin sellar hasta el ejecutor de las 10:40 (MX 10:41) del mismo día; si Amazon aún no la muestra, hasta las 13:40 o 16:40. Mientras tanto aparece como «sin sellar» y «huérfana»: es espera, no daño.
- Una puja sin confirmar descarta los ajustes de ubicación pendientes de ese mercado en ese ciclo (igual que hoy un 5xx).
- Una hoja ausente tras un PUT sin respuesta se libera a la tercera lectura completa.

El punto 6 puede posponer pausas de producto si la ingesta está atrasada. Los puntos 4, 5, 7 y 8 no tocan pujas.

## Archivos y líneas esperadas

| Punto | Producción | Pruebas |
|---|---|---|
| 8 | ninguna | `test_cycle_goldens.py`, `goldens/cycle_e1.json`, `test_api_dashboard.py` (+10) |
| 7 | `cycle_apply.py` +1 | golden y 1 caso |
| 5 | `dashboard_temporada.py` +2 | `test_temporada01_a.py` |
| 4 | `apply_harvest.py` +8 (887), `etiquetas.py` +4 | `test_motor_seis_arreglos.py` |
| 3 | `apply_store.py` +12, `apply.py` +14 (866) | 1 archivo nuevo para 1 a 3 |
| 1 | `apply_reconcilia.py` +30, `apply_store.py` +5 | igual |
| 2 | `apply.py` -5 | igual, `test_apply.py`, `test_motor_seis_arreglos.py` |
| 6 | `productos_io.py` +5 (895) | `test_apply_producto.py` |

No se adelanta nada de la etapa 2: los dos bucles de conciliación siguen separados y `_registra_perdida` queda como está.

## Comprobación y despliegue

- Cada prueba nueva se corre en `93e32180` (debe fallar) y con el cambio (debe pasar); las dos salidas van al PR.
- Batería completa comparada con la base; `replay` sin diferencias.
- `tools/despliegue/desplegar.sh --ensayo`, `desplegar.sh` y `checklist.sh` según `docs/DEPLOY.md`, fuera de las ventanas UTC del encargo. Lo hace el coordinador. Vuelta atrás: `desplegar.sh` con el SHA anterior; las filas `probe` nuevas no afectan al código anterior.

## Fuera de la lista (para el issue #970)

- `apply_reconcilia.py:185-188`: intento sin sello con campaña o grupo apagado y efecto de temporada abierto espera sin límite. Ya pasaba antes del #971.
- Una hoja con puja propia cuya relectura muestre todavía el valor anterior cierra como divergencia. Es la familia del punto 2 sin ser el caso heredado; no hay ningún caso en 522 intentos.
- `app/etiquetas.py` pasa de 1000 líneas en la base.

## Veredicto y ajustes

**Aprobado** el 2026-12-30 por Opus, en sesión propia, sobre `2bf7fb79`, sin P0/P1. Texto en el [PR #972](https://github.com/gon0801/goncloud-Orbit/pull/972#issuecomment-8240673474).

Ajustes posteriores, incorporados arriba:
- P2-1: declarado que una puja sin confirmar descarta los ajustes de ubicación de ese mercado, con su prueba.
- P2-2: las fechas son del horario siguiente del mismo día y el conteo es por ejecutor.
- Del coordinador, a partir del P2-2: una puja sin `bid` en una lectura completa ya no cierra `perdida` en la primera lectura; comparte el conteo de tres del punto 1.
