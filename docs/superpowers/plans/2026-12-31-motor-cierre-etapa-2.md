# Motor de pujas, Etapa 2: construcción con conducta idéntica

Encargo de David del 2026-12-30. Base verificada: `master` en `93e32180` (la Etapa 1 entra antes de codear). El motor corre en vivo en `amazon_mx` y `amazon_us` (config_version 84). Este documento va solo, sin código.

**Reglas de la etapa:** cero cambios de conducta, menos líneas de producción (`app/` + `tools/`) al final que al principio, borrar y juntar en vez de mover, un PR por bloque, y la auditoría `thermo-nuclear-code-quality-review` debe decir PASA en construcción. Nada llega a `master` ni se despliega hasta comprobar los dos ciclos del 2027-01-01.

Las líneas netas de cada punto son **estimaciones sin programar**. La suma ronda **−700** (rango −550 a −750). Cada PR reporta su neto medido con `git diff --numstat <base>... -- app tools` y no se integra si sale positivo, salvo P0 (herramienta, sin producción) y P12 (división pedida por el techo de líneas).

## Hechos medidos en producción

Solo SELECT, 2026-12-30.

| Hecho | Valor |
|---|---|
| Decisiones guardadas | 3004: 2807 `bid`, 118 `pause`, 56 `negative`, 23 `harvest` |
| `bid` con moneda distinta de la de su plataforma | 0 (826 MX en MXN, 1981 US en USD) |
| `decision_sin_aplicar` con `perdida` | 0 |
| Intentos de puja con resultado distinto de `ok:*` | 0, así que tampoco hay `divergencia_readback` |
| Bloqueos de origen de cosecha con intento `ok` y job sin `negative_id` | 0 de 16 |
| `ad_entity_state.acos_target` no nulo | 0 |
| Efectos en `temporada_efecto` | 0 |

## Forma elegida

Se compararon dos formas. La primera junta el código repetido con ayudantes nuevos y deja las firmas; baja poco y no quita parámetros. La segunda, la elegida, pone nombre a lo que viaja junto y borra los envoltorios. Un tipo entra solo si quita parámetros o ramas.

| Tipo | Lleva | Qué quita |
|---|---|---|
| `ContextoHoja` (ya existe) | gana `keywords_propias`, `bloqueos`, `tiene_grupos_fabrica`, `proteccion_version` | el dict `comunes` y los 20 parámetros de `_procesa_grupo` |
| `IntentoBid` | `id_attempt`, `decision_id`, `ad_entity_id`, `old_value`, `new_value`, `moneda`, `sellado` | el segundo bucle de conciliación |
| `CachesBarrido` | `platform`, `ahora`, `modo_economica`, protección, evidencia, reciente, temporada, negativa | 5 `*_fn`, los centinelas `sin_cargar`, 16 parámetros de `revalida_pause` |
| `Corrida` | `cycle_id`, `origen`, `config_id`, `settings`, `modo`, `platform`, `decided_at`, `job_key`, `owner`, `guard`, `tick`, `aplicador_factory` | unos 20 parámetros de `_corre_fases` y su reenvío a apply y presupuestos |
| `Ventanas`, `Tramos` | las fechas de la lectura y sus filas | 16 parámetros y una tupla de 10 en `_lee_tramos` |
| `EdicionConfig` | los 34 campos editables | los 34 parámetros de `proxima_config` |

Firmas que quedan:

```python
reconcilia_bids(conn, aplicador, platform, *, bid_quantizado) -> tuple[int, int]      # igual
_actualiza_cache(conn, ad_entity_id, leido, moneda)
_procesa_grupo(conn, fila, contexto: ContextoHoja, salida: SalidaRecorrido)
proteccion_venta.vetos_de_bloqueo(conn, platform, grupo_id, negativos, *,
    terminos, confirmados, version, ahora) -> dict[str, str]
hygiene.veta_negativos(resultados, vetos) -> tuple[ResultadoTermino, ...]             # puro
harvest_destino.resolver_destino(...)    # la segura: destino apagado es un salto
harvest_destino.identidad_destino(...)   # solo para comparar o migrar identidad
apply_cola.hay_cortes_sin_atender(conn, platform, ahora) -> bool
revalida_pause(conn, aplicador, fila, caches, evidencias=None) -> str | None
revalida_negative(conn, fila, caches) -> str | None
meta_acos(goal, setting, *, margen=None, margen_familia=None, margen_producto=None)
    -> tuple[Decimal | None, str | None]
caso.a_json(valor, *, con_tipo=False)
```

`_fase_lecturas` conserva su firma en toda la etapa: es la entrada que usa la comparación contra producción.

## Bloque A. Lo que dejaron los seis arreglos

### A1. Un solo bucle de conciliación de pujas

**Hecho.** `app/apply_reconcilia.py:78-161` y `:164-251` hacen lo mismo y difieren en cómo sellan. Llamadores: `reconcilia_bids` desde `cycle_apply.py:434` vía `apply.py:251-255`; `_reconcilia_ambiguos_sellados` solo desde `:176`; pruebas en `test_apply.py:1285-1460`, `test_motor_seis_arreglos.py` y `test_arreglos05_a_ciclo.py`.

**Forma.** Un bucle sobre dos consultas, en el orden de hoy: primero los ambiguos sellados y, ya procesados, los sin sello. Un solo `_sella(intento, resultado)`: si el intento está abierto lo sella; si está sellado inserta la fila `probe` y sella esa. Las tres salidas previas a la lectura (ancestro apagado, sin identidad, error de lectura) siguen sin escribir en los sellados, porque un intento sellado no se vuelve a sellar. Y se conserva la excepción del intento sin sello: con ancestro apagado y efecto de temporada abierto (`_con_efecto_temporada_abierto`, `:186`) sigue sin sellarse.

**Etiqueta: queda `perdida`.** El mismo hecho (Amazon conserva la puja anterior) hoy se registra así:

| Camino | Intento | Desenlace |
|---|---|---|
| Ambiguo sellado (`:128-142`) | `probe` `ok:no_aplicado` | `decision_sin_aplicar` `perdida` |
| Sin sello (`:244-249`) | `fallo:divergencia_readback` | `decision_application` con `verify_ok` falso |

`apply_cuota.py:642-647` ya documenta la regla: `perdida` si la puja es la anterior, divergencia solo con un tercer valor. Se corrige el camino sin sello.

**Este es el único cambio observable de la etapa.** Solo ocurre cuando un PUT queda sin respuesta y Amazon no lo aplicó. Cambian el resultado del intento, la tabla donde queda el desenlace y `temporada_efecto.desenlace` (`sin_aplicar` en vez de `divergencia`). Lectores: el cooldown y `v_cambio_bid` solo miran `verify_ok` verdadero; `_SQL_TEMPORADA_CICLO` y `v_decision_huerfana` cuentan las dos tablas igual; nadie filtra por `temporada_efecto.desenlace`. Sí cambia una pantalla: `_SQL_ESTADO_BAJA_DECISIONES` (`app/dashboard_temporada.py`) descarta las decisiones con fila en `decision_sin_aplicar`, así que con `perdida` esa hoja deja de contar en «Pendientes» de Temporadas; hoy, con `verify_ok` falso, sí cuenta. La conciliación corre antes de decidir, así que dura poco. Casos en producción hasta hoy: 0. `test_arreglos05_a_ciclo.py:318` fija `aplicada:False` y pasa a esperar `perdida`.

**Dueño del candado.** `_registra_perdida` (`:69-75`) sella sin preguntar. `_sella` llama `aplicador.exige_dueno()` dentro de la transacción antes de escribir; cubre `perdida` y los demás sellos del bucle. Solo cambia algo si otro proceso tomó el claim a media lectura: hoy se escribe, después se levanta `DuenoDelClaimCambio` y no se escribe nada, como ya hace `confirma_cercada`.

**Etapa 1.** Su punto 1 agrega en `:229-237` el desenlace de la hoja ausente. A1 se programa sobre ese código y mete ese caso como una rama del bucle único.

**Borra:** `_reconcilia_ambiguos_sellados`, `_registra_perdida`, el envoltorio de `apply.py:240-250`. **Neto: −60.**

### A2. Moneda del cache

**Hecho.** `app/apply_store.py:113-123` repite el mapa plataforma-moneda en SQL con `ELSE 'USD'`. Llamadores de `_actualiza_cache`: `apply.py:589,709`, `apply_reconcilia.py:126,142,157,242,248`, `apply_reversa.py:230,273`; `test_apply.py:2878` lo parchea con `*args`.

**Cambio.** `coalesce(s.bid_currency, %s::currency)` con `decision.value_currency`, sin el `JOIN` a `ad_entity`. Las consultas de conciliación y reversa traen `value_currency`. Ningún caso real cambia: las 2807 decisiones `bid` llevan la moneda de su plataforma, y la columna solo se usa cuando el cache no tiene ninguna. **Neto: −4.**

### A3. Vetos por término como un solo mapa

**Hecho.** `app/cycle_grupos.py:375-547`: `_procesa_grupo` tiene 20 parámetros y 173 líneas; `:472-483` hace una consulta por bloqueo confirmado; `:504-509` son dos ramas de veto. Único llamador: `cycle_recorrido.py:346`.

**Corrección al encargo.** Solo una de las dos funciones de `windows.py` la llama `proteccion_venta.py` (`pedidos_recientes_terminos`, `:602`). La otra, `termino_con_clics` (`:639`), la llama `cycle_grupos.py:480`. El cambio las junta igual: ambas terminan en `proteccion_venta.py`.

**Cambio.**
- `proteccion_venta.vetos_de_bloqueo` sustituye a `veredictos_de_bloqueo`. Devuelve un mapa término-motivo con `ya_bloqueado` y los dos motivos de venta.
- Actividad posterior en **una consulta por grupo**: último día con clics por término, hasta el fin de la ventana. `último >= desde` equivale al `EXISTS` de hoy.
- `hygiene.veta_negativos(resultados, vetos)` convierte los `negative` vetados en salto con su motivo. `decide_hygiene` y el replay no cambian. En `cycle_grupos` salen `ya_puestos`, `a_bloquear` y las dos ramas.
- `revalida_negative` llama con `confirmados={}`: su control de bloqueo vivo sigue siendo la lectura en Amazon.
- Con protección apagada (`version` nula) los bloqueos confirmados se siguen vetando, como hoy.
- `_procesa_grupo(conn, fila, contexto, salida)`. `ContextoHoja` y `SalidaRecorrido` pasan de `cycle_hoja.py` a `cycle_grupos.py` para no cerrar un ciclo de imports, y `comunes` (`cycle_recorrido.py:284-298`) desaparece.
- `windows.py` pierde las dos funciones, sus tres SQL y el import diferido (`:613`).
- `tests/test_optimizer_windows.py:205-218`: la lista se deriva de `[n for n in dir(mod) if n.startswith("_SQL_")]` en `windows` y `proteccion_venta`. La lista copiada ya omitía las consultas nuevas.

**Neto: −50.**

### A4. Una entrada para el destino de cosecha

**Hecho.** `app/optimizer/harvest_destino.py:256` `resolver_destino` (sin mirar estado), `:282` `destino_encendido`, `:293` `resolver_destino_encendido`. Quién usa cada una: la segura, `cycle_grupos.py:444` y `apply_harvest_reconciliacion.py:173`; la de identidad, `apply_harvest_contexto.py:116` y `tools/harvest_excepcion.py:154,189,326`; el booleano, `apply_harvest.py:822`. Pruebas: `test_harvest_destino.py`, `test_harvest_excepcion.py`, `test_grupos_legado_0101.py`; `test_architecture.py:725` la lista.

**Cambio.** El nombre corto pasa a ser la segura. La de solo identidad se llama `identidad_destino`. Se borra `resolver_destino_encendido`. `destino_encendido` se queda: contesta otra pregunta (un destino ya congelado) y devuelve `bool`. Los tres usos de identidad y las pruebas cambian de nombre en el mismo PR. **Neto: −12.**

### A5. Una definición de «el bloqueo existe»

**Hecho.** `app/apply_negative.py:101-130` une tres fuentes: el corte verificado, el intento `ok` de la cosecha y el `negative_id` del job. La segunda está contenida en la tercera: cada escritura del intento `ok` guarda `negative_id` en la misma transacción (`apply_harvest.py:452-458` y `:512-514`), y en producción son 16 de 16. `updated_at` del job es igual o posterior al `finished_at` del intento, así que `max(confirmado)` no cambia.

**Cambio.** Se borra la rama del ledger. `bloqueo_ya_vive` (`:143`) contesta otra pregunta (qué hay hoy en Amazon) y se queda. **Neto: −6.**

### A6. La regla de la cola en un solo lugar

**Hecho.** `app/cycle_persistencia.py:55-61` y `app/apply_cola.py:163-170`. **Difieren a propósito y los dos son correctos:**

| Pregunta | `pending_veto` vencida | `released` sin registro | `released` con `decision_sin_aplicar` |
|---|---|---|---|
| Barrido: qué se atiende | sí | sí | sí, se reevalúa |
| Plan del día: si vale abrir un ejecutor extra | sí | sí | no, espera a propósito |

**Cambio.** `apply_cola` define la condición base una vez y de ella salen `_SQL_VENCIDAS` y `hay_cortes_sin_atender`; el plan del día la consulta. `test_cycle.py:1968` nombra `_SQL_ORIGEN_HOY`, que se conserva. Las tres columnas de la tabla se prueban contra las dos funciones. **Neto: +3.** No baja líneas; lo que quita es la segunda copia.

## Bloque B. Lo anterior

### B1. Fachadas de reexportación

Medido con AST (importa / no usa / sin ningún consumidor):

| Fachada | Cuenta | Líneas de import | Consumidores a mover (producción / pruebas) | Destino |
|---|---|---|---|---|
| `apply.py` | 127 / 73 / 32 | −79 | 20 / 14 | `apply_cuota`, `apply_store`, `apply_reversa`, `ads.client` |
| `apply_harvest.py` | 85 / 48 / 30 | −48 | 7 / 10 | `apply_harvest_list`, `_reversa`, `_contexto`, `ads.sp_wire` |
| `retiro_anuncios.py` | 43 / 22 / 14 | −26 | 3 / 6 | `_base`, `_reconcilia`, `_regreso` |
| `bloqueo_dueno_efecto.py` | 30 / 2 / 2 | −2 | 0 / 1 | `bloqueo_dueno_store` |

**Trampas.**
- `AdsApiErrorMutacion`, `ESTADO_PUT_PAUSED` y `ESTADO_PUT_ENABLED` pasan a `ads/client.py` y `_bid_payload` a `ads/sp_wire.py`; `ads/write.py` los importa de ahí. Sin esto los consumidores tendrían que importar `ads.write` y romper la lista de `test_architecture.py:261`. La clase es el mismo objeto, así que los `except` no cambian.
- Parches que dejarían de morder en silencio: `gate_ancestros` y `consume_quota_y_sello` (pasan a `apply_cuota`), `_ledger`, `_sella_ledger`, `_confirma_resumen` y `_tick` (`apply_store`), `_lista_completa`. Regla: el consumidor usa `dueño.nombre` y el parche se mueve al dueño. Cada parche movido se comprueba rompiendo a propósito y viendo la prueba en rojo.
- Candado: extender `test_architecture.py:2559` (sin reexportaciones) a las cuatro.

**Neto: −110** (−28 las dos chicas, −82 `apply` y `apply_harvest`).

### B2. `revalida_pause` y `libera_vencidos`

**Hecho.** `apply_cola.py:449-479` y `:482-501` son envoltorios que solo inyectan 5 `*_fn` desde sus globales; `apply_revalidacion.py:500-520` recibe 16 parámetros; `apply_cola.py:738-800` carga tres cosas con centinelas `sin_cargar`. `libera_vencidos` conserva su firma (`cycle_apply.py:642` y muchas pruebas).

**Cambio.** `CachesBarrido.prepara(conn, kind)` carga en el mismo punto del bucle y con el mismo orden: `pause` carga evidencia, reciente y temporada; `negative`, evidencia y negativa. Carga explícita, no perezosa: una `cached_property` movería lecturas después del LIST de Amazon y cambiaría su transacción. Se borran los dos envoltorios, los `*_fn`, los centinelas y las tres copias de `hoy_utc`. Los parches de `test_pause_economica`, `test_temporada01_d:1389` y `test_productos_meta_ciclo:188` pasan a `apply_revalidacion`. **Neto: −90.**

### B3. Funciones muy grandes

| Función | Cambio | Neto |
|---|---|---|
| `cycle.py:240 _corre_fases` | recibe `Corrida`; la fase de decisión (`:297-420`) pasa a `_fase_decision`; TX3 sigue siendo una transacción | −25 (puede quedar en 0) |
| `cycle_recorrido.py:135 _recorre_plataforma` | arma contexto, recorre hojas y grupos, ubicaciones y presupuestos; recibe lo que ya trae `ContextoHoja` | −20 |
| `cycle_hoja.py:182 _prepara_hoja` | borra los alias de `:189-222` y `:492-528`; usa `caso.BidVigente` para puja, moneda, piso y techo | −40 |
| `lecturas_caso.py:694 lee_plataforma` | `Ventanas` y `Tramos` para `_lee_tramos` (`:601-692`); mismas consultas en el mismo orden | −30 |

**Trampas.** Un `tick()` por cada retorno temprano. El orden hojas, grupos (`_orden_grupos_por_modo_efectivo`) y productos fija los ids de decisión, el FIFO de la cola y el orden de llamadas. `contadores.targets` se asigna antes del corte por `politica is None`. `Corrida` vive en `cycle_target.py`.

### B4. Metas, constantes, configuración, presupuestos y codificador

**Una puerta de la meta.** `goals.py:217,315,349` son tres entradas sobre `_nucleo_target_acos`. Queda `meta_acos`, que devuelve valor y peldaño. Se borran las tres, `_nucleo_target_acos`, `_nombre_goal` y `cycle_grupos._resuelve_target_y_procedencia`. Llamadores: `cycle_hoja.py:300,321`, `cycle_grupos`, `api_dashboard.py:492`, `apply_revalidacion.py:355,399`, `presupuesto_io.py:450`, `propuestas_campana.py:651`, `dashboard_temporada.py:272`, `tools/auto05_mide.py:659`, `tools/auto05_replay.py:509` y unas 40 llamadas en `test_optimizer_goals.py`. También sale `cache_acos_target` (`goals.py:398`), que ya no decide y cuya columna la ingesta escribe siempre nula (0 filas no nulas). Prueba: diferencial de `meta_acos` contra las tres viejas sobre la matriz completa de presente/nulo por peldaño y alcance, escrita antes de borrar. **Neto: −150.**

**Umbral de pausa.** `bid.py:243-258` y `:302-317` son idénticos: quedan en `_umbral_pausa`. La rama «pausa protegida» (`:275`) no es igual entre v1 y v2 y se deja. **Neto: −10.**

**Constantes espejo.** `politica.py:37-46,88-89` repite las de `bid.py:121-154` (hoy amarradas por `test_arq_bids_m.py:53-67`) y `recuperacion.py:43-44` repite `PASO_SUBIDA` y `CENTAVO`. Dueño: `bid.py` y `optimizer/centavos.py`. Se borra la prueba espejo; `test_temporada01_c.py:194` usa la del dueño. **Neto: −8.**

**`proxima_config`.** `config_write.py:670-708`, 36 parámetros. `EdicionConfig` los quita sin tocar llamadores (llave desconocida sigue dando `TypeError`), pero por sí sola no baja líneas. Las bajan dos cosas: `api_write.py:506-536` pasa `cuerpo.model_dump(...)` en vez de mapear campo por campo (−17, deja el archivo bajo 900), y el bloque repetido «si cambió, anota y asigna» queda en `_fija` (−35). El texto y orden de `cambios` forman el nombre de la `config_version`: diferencial viejo contra nuevo por campo (poner, repetir, quitar). Los textos especiales se quedan a mano. **Neto: −50.**

**`cycle_presupuesto.py` (897 líneas).** Ciclos diferidos: `:224` con `cycle_apply`, `:836` con `cycle`, `:838` con `cli`. La CLI (`:741-897`) pasa a `cli_presupuesto.py` (patrón de `cli_bids`). `SinPerfilAplicar` (`cycle_apply.py:55`) pasa junto a `SinPerfilAjuste` (`apply_reversa.py:85`). Se borran `despacha_cli`, `COMANDOS_CLI`, las envolturas de `:879-886` y la copia de `_dsn_de_conn`. No se parte la orquestación de las fases: solo movería código. Prueba: `orbit presupuesto-* --help` idéntico, `test_cycle_presupuesto`, y un AST que impida importar `cycle`, `cli` o `cycle_apply`. **Neto: −16.**

**Un codificador.** `caso.py:609` y `productos.py:854` no son iguales: el de productos pone `"tipo"` primero. Queda `caso.a_json(valor, con_tipo=True)`. Los 15 tipos de producto no tienen campos `dict`, `float`, `list`, `set` ni `Any`, así que las reglas del codificador de casos no los alteran. Única diferencia: un tipo no registrado fallaría con `TypeError` aquí en vez de después en `json.dumps`. Prueba: en solo lectura, `desde_json(guardado).como_json() == guardado` en todas las evaluaciones guardadas y `json.dumps` viejo igual al nuevo, byte a byte. **Neto: −10.**

## Techo de líneas

En la base ya pasan de 900: `app/etiquetas.py` (1195) y `app/api_write.py` (901). `api_write.py` baja con `proxima_config`. `etiquetas.py` no lo toca ningún bloque, y la única salida es mover: P12 lleva los vocabularios de comercio (estimación, retiro, siembra, producto, envíos y promociones, desde la línea 812) a `etiquetas_comercio.py`. `ETIQUETAS` los importa de ahí porque los usa; los demás llamadores importan del dueño, sin reexportar. Es el único PR que no borra (unas +10 líneas). `tools/auto05_mide.py` y `tools/auto05_replay.py` también pasan de 900: son mediciones fuera de línea y quedan fuera de la regla.

## División en PR

| PR | Contenido | Archivos de producción | Depende de | Neto |
|---|---|---|---|---|
| P0 | Herramienta de conducta idéntica | ninguno (`tests/identidad/`) | — | 0 |
| P1 | A1 + A2 | `apply_reconcilia`, `apply_store`, `apply`, `apply_reversa`, `apply_cuota` | P0, Etapa 1 | −64 |
| P2 | A3 | `cycle_grupos`, `cycle_recorrido`, `cycle_hoja`, `proteccion_venta`, `optimizer/windows`, `optimizer/hygiene`, `apply_revalidacion` (una llamada) | P0 | −50 |
| P3 | A4 + A5 | `optimizer/harvest_destino`, `apply_negative`, `apply_harvest_contexto`, `apply_harvest_reconciliacion`, `cycle_grupos` (una llamada), `tools/harvest_excepcion` | P2 | −18 |
| P4 | A6 | `apply_cola`, `cycle_persistencia` | P0 | +3 |
| P5 | B1 chicas | `retiro_anuncios`, `bloqueo_dueno_efecto` y consumidores | P0 | −28 |
| P6 | B1 `apply` y `apply_harvest` | las dos, sus consumidores, `ads/{client,write,sp_wire}` | P1, P3, P4, Etapa 1 | −82 |
| P7 | B2 | `apply_cola`, `apply_revalidacion` | P4, P6 | −90 |
| P8 | `lee_plataforma` | `lecturas_caso` | P0 | −30 |
| P9 | Puerta de la meta | `optimizer/goals` y sus llamadores | P2, P7, Etapa 1 (`dashboard_temporada`) | −150 |
| P10 | Umbral, constantes, `proxima_config` | `optimizer/{bid,politica,recuperacion}`, `config_write`, `api_write` | P0 | −68 |
| P11 | Presupuestos y codificador | `cycle_presupuesto`, `cli`, `cli_presupuesto`, `cycle`, `cycle_apply`, `apply_reversa`, `optimizer/{caso,productos}` | P6, Etapa 1 (`productos`) | −26 |
| P12 | Ciclo grande y techo | `cycle`, `cycle_apply`, `cycle_recorrido`, `cycle_hoja`, `cycle_target`, `etiquetas`, `etiquetas_comercio` | P2, P9, P11, Etapa 1 (`etiquetas`) | −75 |

**Se programan a la vez** (no comparten archivos): P2, P4, P5, P8 y P10, apenas exista P0. **En orden:** P1 (espera la Etapa 1), P2 → P3, {P1, P3, P4} → P6 → P7 → P9, P6 → P11, y P12 al final. P10 comparte `api_write.py` con P6 en líneas de import: el segundo en entrar rebasa.

Archivos de la Etapa 1 que se tocan: `apply_reconcilia` (P1), `apply` (P1, P6), `apply_harvest` (P6), `productos` (P11), `etiquetas` (P12), `dashboard_temporada` (P9). `productos_io` no se toca.

**Cómo se integra.** Todos los PR de la etapa apuntan a la rama `feat/motor-cierre-etapa-2`, creada desde `master` en `93e32180`, y entran en ella al aprobarse; no hay pila de ramas. La Etapa 1 entra en esa rama cuando quede lista. La auditoría del conjunto se hace sobre ella y a `master` llega una sola fusión, después de comprobar los ciclos del 2027-01-01. «Depende de» dice qué tiene que estar ya en la rama antes de programar ese PR.

## Prueba de conducta idéntica

P0 la construye en `tests/identidad/` (pytest no la recoge). Un comando, igual en cada bloque:

```bash
python tests/identidad/identidad.py --base <sha> --head HEAD            # todos los pasos
python tests/identidad/identidad.py --base <sha> --head HEAD --siembra  # debe salir en rojo
```

Deja todo en `.interno/identidad/<base>-<head>/` (`resumen.md` más las salidas crudas). Las salidas crudas llevan pujas y términos: no se publican. En el PR van el resumen, ids internos, motivos y conteos.

| Paso | Qué hace | Rojo si |
|---|---|---|
| 1. Replay | Las 3004 decisiones guardadas con `replay.reproduce`, árbol base y árbol nuevo | difieren, o se ejercitan menos decisiones que las que hay en la base de datos |
| 2. Producción | `_fase_lecturas` de MX y US con el mismo `ahora`: hoy, 2027-01-01 09:40 y 2027-02-08 09:40 UTC. Compara `pendientes` completos, contadores, saltos por motivo y meta | difieren, o las decisiones de hoy o las de temporada del 01-01 son 0 |
| 3. Llamadas y escrituras | Un plugin de pytest anota, por prueba, cada petición a `httpx.MockTransport` (método, ruta, cuerpo, en orden) y cada `INSERT`, `UPDATE` o `DELETE` (tabla, verbo, parámetros, sin relojes ni uuids). Corre las pruebas del motor en base y en nuevo | difieren fuera de `esperadas.txt` del PR, el total es 0, o falta una prueba |
| 4. Goldens | `test_cycle_goldens.py` sin `ORBIT_GOLDEN_ACTUALIZA` | cualquier diferencia |
| 5. Batería | Suite completa en 4 tandas, comparada por nombre de prueba con la base (se guarda por SHA) | una falla que la base no tiene |

**Cómo corren 1 y 2.** En `goncloud`, en un contenedor temporal con la imagen de `orbit-app-1`, con límite de CPU y memoria, que lleva los dos árboles `app/` y se borra al salir, también si falla. Usa `ORBIT_DSN_READ` con la sesión en solo lectura y bloquea toda petición HTTP: no hay cliente de Amazon. La TX2 no escribe; los `INSERT` viven en TX3. El paso 2 corre base, nuevo y otra vez base: si las dos bases difieren, los datos cambiaron a media corrida y se repite. No dispara ciclos.

**Horario.** Comparte servidor con el motor en vivo. La herramienta no entra a `goncloud` durante 05:00-07:05, 08:05-08:35, 09:00-10:55, 11:25-11:50, 12:10-13:20, 13:30-14:15, 16:00-17:00 ni 17:30-17:45 UTC: comprueba la hora ella misma y se niega.

**Fechas simuladas.** En el futuro los datos están viejos y la guarda de plataforma saltaría todo, con 0 decisiones. Para 01-01 y 02-08 la herramienta la anula en los dos lados, y lo dice en el resumen. El regreso del 02-08 necesita un episodio abierto, que no existe antes de los ciclos del 01-01: ese paso se repite después, antes de integrar, y hasta entonces el regreso queda cubierto solo por el paso 3.

**No pasa en vacío.** `resumen.md` lista decisiones por `kind`, entidades, grupos, términos, motivos de salto distintos, decisiones de temporada, peticiones por ruta y escrituras por tabla. `--siembra` aplica tres mutaciones de una línea en una copia y exige rojo en cada una: un factor de puja (paso 1), el texto de un motivo de salto (paso 2) y el orden de `_SQL_VENCIDAS` (paso 3).

**Tiempo.** La batería completa tardó unos 15 minutos en 4 tandas (2026-11-25); base y nueva son 30, con la base en cache después. Los pasos 1 a 4 no están medidos: P0 los mide y lo anota aquí.

## Matriz de fallos

Todo es «igual que hoy» salvo lo dicho en A1. Las condiciones se miden al nivel de hoy: la puja por hoja, el bloqueo por grupo y término, el destino por campaña y grupo, la cobertura por mercado y día, el claim por plataforma. Transitorio: timeout, red, 429, 5xx. Global: 401/403.

| Frontera que se mueve | Transitorio | Global | Vacía o incompleta | Pieza vecina | Reinicio, día, modo | Prueba |
|---|---|---|---|---|---|---|
| LIST de la conciliación (P1) | sellado: espera; sin sello: `readback_ambiguo` | aborta la fase | sin fila: espera; fila sin puja propia: `perdida` | ancestro apagado: igual que hoy por camino | se retoma por lectura, nunca se reenvía | `test_apply.py::test_reconcilia_bids_*`, `test_p3_put_sin_respuesta_*`, paso 3; nueva: claim robado, cero escrituras |
| Sello y cache en base (P1) | error de base aborta | no aplica | moneda del cache nula: la de la decisión | no aplica | sello, desenlace y cache en una transacción | `test_arreglos05_a_dueno_desplazado_*`, nueva de moneda |
| Lecturas de vetos (P2) | error de base aborta TX2 | no aplica | día sin descargar o pedidos nulos: no bloquea | protección apagada: solo `ya_bloqueado` | sin estado propio | `test_p1_*`, `test_p4_*`, paso 2 |
| Destino y bloqueos confirmados (P3) | error de base aborta | no aplica | sin fila de estado: apagado | grupos sin tablas: camino de hoy | job a medias: su tabla por fase | `test_p2_*`, `test_p4_el_bloqueo_de_origen_de_una_cosecha_cuenta`, `test_harvest_destino.py` |
| Plan del día y cola (P4, P7) | el horario falla y el siguiente reintenta | detiene | protección, meta o cuota: la fila queda `released` | escalera fuera de `live`: no abre ejecutor | ejecutor caído: el siguiente horario lo abre | `test_p5_*`, `test_apply_cola.py`, tabla de A6 |
| Lecturas de Amazon en la revalidación (P6, P7) | `sin_respuesta`, sigue `released`; 429 corta como hoy | detiene | lista incompleta: como transitorio | igual que hoy | antes de la cuota no queda nada abierto | pruebas de cola y `test_d3_adversary.py`, paso 3 |
| Clases y parches que cambian de dueño (P6) | igual | el mismo objeto de excepción llega al mismo `except` | igual | igual | igual | paso 3 y parches rotos a propósito |
| TX2, TX3 y ciclo (P8, P9, P11, P12) | igual | igual | igual | igual | TX3 sigue siendo una; modo y cierre de día sin cambio | pasos 2 a 5 |

## Fuera de alcance

Para el issue #970: los envoltorios `apply.reconcilia_bids` y los `*_fn` de reversa que parecen existir solo para parchearse; `DIAS_EFECTO` espejo de `goals.COOLDOWN`; y `tools/auto05_*.py` sobre 900 líneas.

## Veredicto del plan

**Aprobado** el 2026-12-30 por Opus, en sesión propia y contexto limpio, sobre `1c0d8eca`: listo, sin cambios requeridos. El texto completo está en el [PR #973](https://github.com/gon0801/goncloud-Orbit/pull/973). Fue lectura estática; no verificó las cifras de producción ni las estimaciones de líneas. Sus dos notas opcionales quedaron incorporadas en A1. La forma de integrar, la herramienta en contenedor temporal y su horario se añadieron después del veredicto, por decisión del coordinador.

## P13. Lo que pidió la auditoría del conjunto

La auditoría sobre `733d5cce` dio funcionamiento PASA y construcción NO PASA por dos puntos, B1 y B2. P13 los cierra junto con las notas 4, 5, 6, 7, 8 y 10, que son restos de esta etapa. Las demás notas van al issue #970. Reglas de la etapa sin cambios: conducta idéntica y neto negativo. Va contra `feat/motor-cierre-etapa-2`, un commit por punto (B1, B2, restos). Base de la comparación: `e687322a`. Los hechos se comprobaron en `e687322a`; los dos defectos ya estaban en `master`.

### P13-B1. Las hermanas de cosecha llaman directo

**Hecho.** `apply_harvest.py:302-342` son tres envoltorios que pasan `_avanza`, `_termina_cola`, `apply_harvest_list._lista_completa` y el módulo `notifica`, siempre los mismos, por tres funciones de `apply_harvest_hermanas.py`. `_termina_cola_si_applying` de `apply_harvest` no tiene llamadores.

**Cambio.**
- `_avanza`, `_termina_cola` y sus dos SQL pasan a `apply_harvest_list.py`, donde vive `_Job`.
- Salen los tres envoltorios y los cuatro parámetros. `apply_harvest` usa `apply_harvest_hermanas._paso_hermanas` y la conciliación, `apply_harvest_hermanas._cierra_o_sigue`.
- Los tres consumidores escriben `apply_harvest_list._avanza` y `apply_harvest_list._termina_cola`, también la conciliación, que hoy entra por el alias `_ejecucion`.
- Las hermanas escriben `apply_harvest_list._lista_completa`. Importar el nombre suelto dejaría mudos los parches puestos en el dueño.
- Cuatro parches pasan de `apply_harvest._termina_cola` al dueño: tres en `test_apply_harvest.py` y uno en `test_d3_adversary.py`. Cada uno se comprueba rompiendo a propósito.

**Neto estimado: −60.**

### P13-B2. Una sola lectura de la meta vigente

**Hecho.** Cinco sitios leen las mismas filas con `apply._SQL_GOALS_ENTIDAD`, las separan por alcance y llaman `resuelve_goal`: `apply.py:214-237`, `apply_cola.py:302-313`, `apply_revalidacion.py:397-404` y `:533-542`, y `apply_harvest_contexto.py:39-44` (con tres llamadas: una propia y dos de la conciliación).

**Cambio.** `apply_cuota.goal_vigente(conn, platform, campaign_id) -> g.Goal | None`, con la consulta a su lado. Los cinco sitios la llaman donde hoy consultan. No va en `optimizer/goals.py`: `test_sql_del_modulo_parsea_como_postgres` fija que su único SQL es `_SQL_EN_COOLDOWN`. Salen `_goal_del_grupo` y el import de `apply` en `apply_cola`, `apply_revalidacion` y `apply_harvest_contexto`; tres pruebas de `test_pause_economica.py` y una de `test_d3_adversary.py` nombran la consulta en su lugar nuevo.

**Por qué no cambia el resultado.** El orden de columnas es el de los campos de `Goal`. Cuatro sitios se quedan con la última fila de cada alcance y la cosecha con la primera, pero `goal_unico_campana` y `goal_unico_plataforma` (`migrations/0001_initial.sql:723-726`) admiten una sola, y `scope` solo vale `campaign` o `platform`.

**Neto estimado: −40.**

### P13-restos

| Nota | Cambio | Neto |
|---|---|---|
| 4 | `_SQL_CAMPANAS` y `_SQL_DECISORAS` (`cycle_recorrido`) y la plantilla de campañas del dashboard dejan de leer `acos_target`, que se desempaca y se tira. En `_SQL_CAMPANAS` sale también el `LEFT JOIN` que solo servía para eso; el estado es único por entidad y esos ids solo filtran las metas | −3 |
| 5 | `cycle_presupuesto.py:586,603`: salen los `if dsn`. El único llamador pasa `_dsn_de_conn(conn)` de una conexión abierta | −1 |
| 6 | `apply_reversa` captura `AdsApiErrorMutacion` de `ads/client.py`; sale el parámetro `error_mutacion_cls` | −2 |
| 7 | Se corrigen los textos falsos de `apply_negative`, `apply_harvest_reconciliacion` y `apply_harvest`. En `apply_negative` suben al tope los imports diferidos de `apply_harvest_list` e `id_de_ack`, sin ciclo; por módulo (`apply_harvest_list.x`). El diferido de `apply_cola_ejecuta` se queda: ahí el ciclo es real | −10 |
| 8 | Sale la reexportación de `SinPerfilAjuste` en `apply_ajustes`; nadie la usa | −1 |
| 10 | `Corrida` se arma con argumentos por nombre | 0 |

**Neto total estimado de P13: −115** (rango −90 a −125).

### Matriz de fallos de P13

Todo queda igual que hoy. B1 y B2 no cambian ninguna frontera: cambia quién escribe la llamada, no cuándo corre, con qué datos ni en qué transacción.

| Llamada que cambia de manos | Error de base | 401/403 | 429, timeout, 5xx | Lista vacía o incompleta | Prueba |
|---|---|---|---|---|---|
| `_avanza` y `_termina_cola` desde las hermanas (B1) | aborta su transacción y se propaga; fase y cola quedan como estaban | no aplica | no aplica | no aplica | `test_fabrica_f2_hermanas.py`, parches de `test_apply_harvest.py`, paso 3 |
| `_lista_completa` de las hermanas (B1) | no aplica | se propaga y detiene, sin avanzar el job | se propaga como hoy | incompleta: `list_truncado` o `list_ambiguo`, cuenta un ciclo; vacía y completa: se puede crear | `test_previo_truncado_cero_post_y_pendientes`, `test_posterior_truncado_en_ciclo_3_cierra_por_tope`, paso 3 |
| Aviso de hermanas pendientes (B1) | no aplica | no aplica | envío fallido: `envio_fallido` y el job cierra igual | no aplica | `test_ciclo_3_cierra_done_con_pendientes_y_alerta_veraz` |
| `goal_vigente` en los cinco sitios (B2) | se propaga; ningún `except` de esos sitios atrapa errores de base | no aplica | no aplica | sin filas: `None`, y cada sitio conserva su salida | comparación viejo contra nuevo (abajo), `test_pause_economica.py`, paso 2 |

| Meta que hay | Resuelve | Qué hace cada sitio (sin cambio) |
|---|---|---|
| Ninguna | `None` | modo `shadow` en apply y en cola; pausa sin target; piso y techo por moneda; cosecha `sin config`; revalidación de cosecha `ya_no_califica` |
| Solo de plataforma | la de plataforma | se usa entera |
| De campaña sin target | la de campaña, sin mezclar con la de plataforma | la pausa sigue la cascada de `meta_acos`; la revalidación de cosecha usa el target congelado y, sin él, `ya_no_califica` |
| De campaña deshabilitada | la de campaña | tapa a la de plataforma |

**Reinicio a mitad de la cosecha.** El job guarda en `harvest_job` su fase, las hermanas y los ciclos en la misma transacción de cada avance. Al reiniciar, la conciliación lo retoma desde ahí y decide por lectura. B1 no toca esas transacciones. Modo y cierre de día: sin cambio. Prueba: `test_reanudacion_retoma_indice_y_huerfanas_no_cierra` y `test_crash_sin_ack_nunca_marca_propio`.

**Comparación de B2, antes de borrar.** Una prueba temporal llama los cinco caminos viejos y `goal_vigente` contra una base con el esquema real, en todas las combinaciones: sin meta, solo plataforma, solo campaña y las dos; con y sin target; los tres modos; habilitada o no; piso y techo; con y sin terna de cosecha. Tiene que dar rojo con un error puesto a propósito. No se sube: al borrar los caminos viejos deja de tener contra qué comparar.
