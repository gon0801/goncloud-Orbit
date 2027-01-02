# Precios automaticos de Amazon: arreglos para pasar la auditoria — Plan (Fase 0)

**Objetivo.** Que los frenos, avisos, metas y construccion del motor de precios se implementen sin riesgo ni ambiguedad: diseno, matriz de fallos, migraciones, config y pruebas rojo->verde para los puntos 4 a 10, 12 y 13 del encargo de precios-arreglos.

**Alcance del plan.** Puntos 4, 5, 6, 7, 8, 9 y 10 (frenos y fallas), 12 (metas al margen actual) y 13 (construccion). Los puntos 1, 2, 3 y 11 no llevan plan: pantalla y motivo de lo saltado, avanzan por su lado.

**Restricciones que no cambian.**

- `precio_modo_global` sigue `shadow` al terminar este encargo. Ninguna parte de este plan lo enciende, ni temporalmente.
- Cero escrituras a Amazon, Mercado Libre, Shopify, Odoo o contabilidad. No se liberan retenciones de la compuerta.
- No se tocan metas de Mercado Libre, ni `precio_modo_universo`, ni el motor de pujas, fracciones o temporada.
- Repo publico: aqui solo hay porcentajes, conteos estructurales, identificadores internos y rutas de codigo. Sin importes, costos, ganancias, pedidos ni SKU con margen. La foto de metas del punto 12 vive fuera del repo.

## Como se verifico

`graphify-out/graph.json` no existe en este arbol (comprobado antes de buscar), asi que la lectura fue directa sobre `e2428e02`. Cada pista del encargo se contrasto con el codigo; el detalle va abajo. Las afirmaciones que dependen de datos de produccion (los dias que cita la auditoria) se re-verifican al implementar con `SELECT` de solo lectura; el mecanismo en codigo ya se sostiene por si solo.

## Hechos comprobados (e2428e02)

### Punto 4 — se sostiene completo

- Un rechazo de la plataforma vuelve como `ResultadoCambio(id_cambio=N, estado="error", motivo=codigo)` sin excepcion (`app/precio/cambios.py:226-233`, via `_escribir_y_sellar`; la fila nace con INSERT+COMMIT antes del PATCH, asi que `id_cambio` siempre existe en un rechazo real).
- `_aplicar_pendientes` suma `escritas` solo con `res.id_cambio is not None` (`app/precio/corrida.py:615-618`), sin mirar `estado`, y no agrega nada a `errores`.
- El cortacircuito SI avanza con el rechazo (`corrida.py:615`), pero `errores` queda vacio, `precio_corrida.errores = 0`, el CLI sale 0 (`app/cli_precio.py:199-202` solo sube el codigo de salida con `resumen.errores` no vacio) y `avisar_precio` solo manda `no_confirmado`, `huerfana_sin_patch` y `compuerta` (`app/precio_avisos.py:349-377`).
- `CambioErrorPrecio` y `CorteErroresPrecio` existen con builder y familia (`app/precio_avisos_texto.py:248,281`; `app/precio_avisos.py:100-101`) y ya son urgentes (`:134-143`); nadie produce su payload.
- La prueba `test_s3_cinco_errores_seguidos_cortan_con_corte_errores` fija `(5, 0, 2, [])` (`tests/test_precio_corrida.py:4720-4758`): cinco rechazos contados como escritas y cero errores.
- Codigos reales del acuse de Amazon (`app/spapi/precio_mercado.py:677-684`): `PATCH <ruta> lwa` (fallo de token), `PATCH <ruta> red` (red), `PATCH <ruta> <status>` (403, 429, 5xx, ...). El cliente reintenta 401 una vez con refresh forzado de token y 429 una vez honrando `Retry-After`; 5xx y red no se reintentan (`app/spapi/write_client.py:18-22,204-216`).

### Punto 5 — se sostiene el mecanismo

- La base de comparacion de la compuerta es `DISTINCT ON (listing_id)` sobre la decision previa mas reciente que no caiga en un dia con retencion sin soltar (`app/precio/compuerta_io.py:42-62`).
- Las retenciones `movimiento_masivo`/`insumo_sistemico` solo nacen en `_aplicar_pendientes` para decisiones `subir`/`bajar` (`app/precio/corrida.py:452,482,555,561,565`): un dia con salto pero sin movimientos deja la medicion con causa en `precio_compuerta_medicion`, pero sin filas en `precio_retencion` que excluyan ese dia como base.
- Una decision `no_evaluado` (incluida `no_a_la_venta`, `corrida.py:370`) no trae cuenta (`m_actual` y costo NULL); como base produce pares `(None, None)` que no comparan (`compuerta_io.py:174-205`; `app/precio/compuerta.py:198-235`: sin comparables la deriva no dispara).
- Combinado: un dia sin cuenta valida (publicacion fuera de venta, dia `no_evaluado`, o insumo que no llego) hace que el dia siguiente compare contra el dia post-salto; el salto se vuelve invisible para siempre. Los dias citados por la auditoria se re-verifican con `SELECT` de solo lectura al implementar.

### Punto 6 — se sostiene

- `motivo_regla11` solo frena subida (`p_estrella > 2 * p_actual` -> `precio_mayor_al_doble`, `app/precio/reglas.py:44-58`).
- En `_mover`, la bajada solo tiene tope por escalon (`techo_centavo(p_actual * (1 - escalon_max_pct))`, `reglas.py:434-437`); no hay piso global, y `p_actual` baja con cada escalon, asi que pasos sucesivos rodeadan cualquier limite medido contra el precio corriente (con `cooldown` de `dias_entre_cambios` entre pasos, `reglas.py:295-315`).

### Punto 7 — se sostiene como ausencia

- Nada compara el costo de hoy contra el costo vigente cuando se fijo la meta. El ancla existe sin migracion: la primera decision bajo la meta vigente trae su costo (`precio_decision.c_valor`) y el goal trae `valid_from` (`migrations/0039_precio.sql:60-86`). Si la meta nacio hoy, el freno queda inerte ese dia (se documenta como limite).

### Punto 8 — se sostiene

- `ultima_subida` devuelve la ultima subida aplicada sin mirar bajadas posteriores ni caducidad (`app/precio/fuentes.py:408-425`).
- La ventana posterior del trafico es `(subida, hoy-1]` sin tope de dias (`app/precio/ventas.py:97-121`).
- Consumidor unico: `construir_lectura_unidad` -> `evaluar_senal` (`app/precio_mercado_base.py:148-156`).

### Punto 9 — se sostiene

- `cerrar_huerfanas` excluye reversas (`NOT c.es_reversa`, `app/precio/cambios.py:566-574`) y el cierre por observacion cubre estados `enviado`/`error`, no `pendiente` (`cambios.py:611-621`): una reversa muerta entre el INSERT y el PATCH queda `pendiente` para siempre.
- Esa fila bloquea la publicacion: todo reintento la ve abierta (`_hay_cambio_abierto`, `cambios.py:236-244`, cuenta `pendiente`/`enviado`) y el indice unico de abierto la vuelve visible.
- La salud de la pantalla tambien la oculta (`_SQL_HUERFANAS_PRECIO` con `NOT es_reversa`, `app/api_precios.py:46-52`).

### Punto 10 — se sostiene

- `fx_max_dias = 3` solo en `amazon_us/fbm` (`app/estimacion_universo.py:97-104`); los otros tres universos tienen `None`. Con tasa vieja la decision sale `no_evaluado(fx_desactualizado)` (`app/estimacion_insumos.py:580-600`).
- `MOTIVOS_INSUMO_ATRASADO = {oferta_desactualizada, valoracion_desactualizada}` (`app/precio/compuerta.py:78`): `precio_sin_observar` nunca espera.
- No existe aviso de cobertura por insumo (mas de la mitad de lo a la venta sin evaluar). `insumo_atrasado` espera hasta 21:00 UTC solo si la mayoria del lote no tiene el insumo del dia (`compuerta.py:86-95`).
- Antes de mover `fx_max_dias`: censo de solo lectura por universo (cuantas decisiones quedaron `no_evaluado(fx_desactualizado)` por dia en la ultima ventana) para ver a quien afecta; mover el limite queda como decision aparte, no entra en estos PRs.

### Punto 12 — se sostiene, con dos hallazgos nuevos

- El tope vive en DOS capas, no una: `CHECK precio_goal_banda ... BETWEEN 0.10 AND 0.60` en la tabla (`migrations/0039_precio.sql:73-74`) y las claves `precio_goal_min_pct`/`precio_goal_max_pct` (`app/precio/config.py:183-188`; `app/precio/goals_write.py:156-191`). Subir el tope a 0.65 exige migracion con reversa, no solo config.
- Consumo del tope verificado: solo la banda de metas al escribir. `banda_desde_settings` lo usan el tool (`tools/precio_goal.py:235`), el router (`app/api_precios_write.py:216`) y `tools/reancle_goals_s4.py:248`; el campo `ConfigMotor.banda_goal` no tiene lector en produccion (solo pruebas). Nada mas usa el tope para otra cosa.
- `tools/precio_goal.py` aplica UN modo por corrida (`--mode`, default `shadow`, `tools/precio_goal.py:408`): conservar el modo de cada meta exige dos pasadas (una por modo), no un cambio del tool.
- El vocabulario de plataformas del tool incluye `meli` (`app/precio/goals_write.py:112`): la ceremonia filtra explicitamente a `amazon_mx` y `amazon_us`.

### Punto 13 — se sostiene completo

- `revertir_lote` en `app/precio/reversas.py:336-385` recibe siete dependencias `=None` con fallback de import diferido; su unico llamador (`app/precio/cambios.py:537-563`) siempre se las pasa. `cambios.py` importa `reversas` arriba (`:33,40-52`): acoplamiento en dos direcciones.
- `siembra._referencia` (`app/precio/siembra.py:271-349`) reabre la lista cruda de `componentes` y re-deriva tasa de ISR, divisor de IVA y envio cobrado, en vez de la cuenta tipada del lector unico (`app/estimacion_reader.py`).
- La misma consulta de config vive en cinco lugares (`app/precio/fuentes.py:85`, `app/precio/goals_write.py:173`, `app/precio/corrida.py:450` usada en `:461` y `:667`, `app/precio/reversas.py:171`) pese a `app.db.settings_vigentes` (`app/db.py:113`). `app/precio` no puede importar `app.db`: candado de pureza (`tests/test_architecture.py::test_precio_puro_sin_io`), asi que la consolidacion vive dentro del paquete `precio`.
- El orden de modos vive tres veces (`app/precio/config.py:36`, `app/precio/compuerta.py:45`, `app/precio/fuentes.py:110`); la banda se valida dos veces (`config.py:183-188`, `goals_write.py:156-191`).
- `_aplicar_pendientes` (`corrida.py:486-618`, ~132 lineas) acumula cinco mutables y relee catalogo, config y goal por fila. El presupuesto de 900 lineas por modulo ya es candado del repo (`tests/test_architecture.py:12,262`).
- Simbolos sin llamador productivo (solo pruebas o solo reexport): `miembro_que_manda` (`app/precio/puerto.py:309`), `evaluar_cohorte`/`LecturaCohorte` (`app/precio/ventas.py:44,66`), `ConfigMotor.modo_de` (`app/precio/config.py:149`), `CotizacionVerificada` (`app/precio/tipos.py:548`), `tipos.TasaFx` (`app/precio/tipos.py:248`; `app/fx.py` tiene el suyo y `tests/test_fx_sync.py` importa de `app.fx`), `leer_positivo` (`app/precio/config.py:255`), `validar_freno_dias_error` (`app/precio/corrida.py:188`), `flanco_umbral` (`app/precio_avisos_texto.py:404`, importado y reexportado en `app/precio_avisos.py:45,83`, sin llamador).

## Diseno

### Orden de trabajo: D primero, B encima, 12 al despliegue

1. **PR-D** (punto 13): simplificacion sin cambio de comportamiento. Dentro del PR: D.1 direccion unica cambios->reversas, D.3 consolidacion de config y modos, D.5 simbolos muertos, D.2 lector unico de la cuenta, D.4 refactor de la corrida. El punto 4 NO se corrige en PR-D: primero queda verde el equivalente comportamental.
2. **PR-B1** (puntos 5, 6, 7, 8): frenos de decision (compuerta base, piso de bajada, costo cambiado, trafico caduco) sobre la estructura de PR-D.
3. **PR-B2** (puntos 4, 9, 10): corrida y avisos (conteo de rechazos, corte por acceso, huerfanas de reversa, espera y cobertura de insumos), con la migracion de sellos de aviso.
4. **PR-12** (punto 12): migracion del CHECK + cambio de la unica clave existente; se mergea cuando toque, y la ceremonia corre en la fase de despliegue, despues de A, B y D en produccion.

Cada PR entra por PR a `master` con sus pruebas en verde y sin `--no-verify`. Los PRs de D y B no tocan pantallas del dashboard (los puntos 1-3 van por otro lado), asi que no requieren fichas de `verify-orbit`.

### D.1 — `cambios` <-> `reversas`: direccion unica

Hoy `cambios.py` importa `reversas` y `reversas.py` re-importa `cambios` diferido con siete dependencias `=None`. El cambio invierte a una sola direccion **reversas -> cambios**:

- `reversas.revertir_lote` pierde las siete dependencias `=None` y el fallback: importa arriba de `app.precio.cambios` lo que necesita (`_normalizar_ahora`, `_fila_cambio`, `_unidad`, `_revertir_fila`, `CambioNoReversible`, `PublicacionSinSku`, `ResultadoReversion`). Ya no hay ciclo: `cambios.py` deja de importar `reversas`.
- `cambios.py` pierde su envoltorio `revertir_lote`, `planear_reversa` reexportado y los nombres de `reversas` en `__all__` (`:56-81`). El kernel (`_ejecutar_cas`, `_revertir_fila`, `_fila_cambio`, `_unidad`) se queda en `cambios` (es la maquina compartida con `aplicar`).
- Llamadores migrados a `reversas.planear_reversa`/`reversas.revertir_lote`: `app/api_write.py`, `tools/precio_reversa.py` y las pruebas que importan via `cambios`.

**Pruebas.** Candado nuevo en `tests/test_architecture.py`: `app.precio.cambios` no importa `app.precio.reversas` (rojo en master porque hoy si; verde en PR-D). La suite existente de reversas (`test_precio_write.py`, `test_promociones01_p2_motor.py`, `test_precio_corrida.py`) pasa sin cambios comportamentales, con imports actualizados.

### D.3 — config y modos: un lector, un orden, una banda

- Lector unico dentro del paquete: `app/precio/config.py` gana `settings_vigentes(conn)` (recibe `conn`, sin importar `app.db` para respetar la pureza); `fuentes.config_vigente_settings`, `goals_write.py:173`, `corrida._SQL_SETTINGS_VIGENTE` (`:450`, usada en `_modo_releido:461` y en `correr:667`) y `reversas._SQL_SETTINGS_VIGENTE_LOTE` (`:171`) pasan a llamarlo. El semantico de releer config por fila en `_modo_releido` y antes de cada escritura (E.2) se conserva: lo que se consolida es la consulta y la validacion, no la frecuencia.
- Orden de modos unico: `config.py` exporta el orden (`MODOS` ya existe; se agrega `MODOS_ORDEN`). `compuerta.modo_efectivo` y `fuentes.universos_encendidos` lo consumen; muere el dict local de `fuentes.py:110`.
- Banda validada una vez: `banda_desde_settings` se muda a `app/precio/config.py` (la hoja del paquete) y `goals_write` la reexporta para no romper a sus consumidores (`tools/precio_goal.py`, `api_precios_write.py`, `reancle_goals_s4.py`); `leer_config_motor` la usa en vez de validar por su cuenta. Ola de migrar-llamadores-y-borrar: la copia vieja de `goals_write` desaparece en el mismo PR.

**Pruebas.** Las de contrato existentes (`test_precio02_contratos.py`) pasan iguales; candado nuevo: una sola definicion de la consulta de settings dentro de `app/precio` (grep en candado, rojo en master, verde en PR-D).

### D.5 — simbolos muertos

Borrado con sus pruebas dedicadas (no con llamadores): `miembro_que_manda` y sus dos pruebas de negocio/contrato, `evaluar_cohorte`/`LecturaCohorte` y las tres pruebas de `test_precio_reglas.py`, `ConfigMotor.modo_de` y sus aserciones en `test_precio02_contratos.py`, `CotizacionVerificada` y su prueba, `tipos.TasaFx` (sin pruebas propias), `leer_positivo` (alias, sin pruebas), `validar_freno_dias_error` (parametrize de `test_precio_d0.py:412`), `flanco_umbral` (import/`__all__` en `precio_avisos.py` y pruebas de `test_precio_pantalla.py`). `EstadoSeguridad.cohorte` no se toca (no depende de `LecturaCohorte`; es `None` por contrato).

**Pruebas.** Barrido exacto post-borrado (ver seccion de validacion): cero hits en `app/`, `tools/`, `verify/`, `scripts/`, `.cursor/`, `tests/`, `tools/despliegue/crontab-orbit.txt` y las lineas de cron de `docs/DEPLOY.md`. Quedan fuera `docs/evidencia/` y `docs/superpowers/` (historial congelado; el script `docs/evidencia/repricing-01/D.0/verificar_config.py` que importa `validar_freno_dias_error` es artefacto historico, no se ejecuta hoy).

### D.2 — cuenta del margen: lector unico

`estimacion_reader` es el lector unico de la cuenta. El cambio:

- `estimacion_reader` expone la cuenta tipada que `_referencia` necesita (costo, ingreso, envio, tasa de ISR, divisor de IVA, envio cobrado, fee variable/fijo y su base). Si la lectura no cuadra, el lector entrega motivo (los mismos de hoy: `sin_escenario`, `oferta_ausente`, `fee_no_utilizable`, `referencia_sin_derivar`).
- `siembra._referencia` consume esos valores tipados y deja de reabrir `componentes`: muere `_componente` y la re-derivacion de `tasa_isr`/`divisor_iva` (`siembra.py:271-349`). La formula de `precio_estrella` no cambia.
- Compatibilidad de tipos: `LecturaHoy` gana los campos tipados; el tool y el router no cambian de interfaz.

**Pruebas (diferencia cero).** Comparador de solo lectura `tools/precio_compara_referencia.py`: para toda meta vigente con lectura disponible, recalcula `p_estrella` por el camino viejo (componentes crudos) y el nuevo (cuenta tipada) sobre los mismos datos y exige igualdad exacta (`Decimal`). Es prueba automatizada sobre base local (`test_arq_precio_*` o nueva) y chequeo manual antes/despues del despliegue de D: cero diferencias sobre produccion. Rojo->verde: la prueba nueva falla en master solo si se introduce divergencia; en PR-D pasa por construccion. (No es una prueba que "falle antes": es la prueba de equivalencia que gatea el PR.)

### D.4 — corrida: contexto inmutable y una funcion por fila

- `ContextoCorrida` (frozen dataclass): `conn`, `mercado`, `platform`, `hoy`, `ahora`, `owner`, `corrida_id`, `config`, `motor`, `modo_global`, `modo_universo`, `freno_dias`.
- `AcumuladorCorrida`: `decisiones`, `escritas`, `virtuales`, `retenidas`, `saltadas`, `errores` (tuple inmutable con `replace`), `cortacircuito`, `parche_sin_sellar`, `corte_por_acceso` (para B.4).
- `_aplicar_pendientes` se parte en `aplicar_fila(ctx, acum, fila)` (una funcion por decision, releyendo catalogo/config/goal por fila como hoy) mas el bucle delgado. `_decidir_pendientes` conserva su forma con el contexto compartido.
- Si `corrida.py` supera el presupuesto de 900 lineas, el executor de fila sale a modulo propio (`app/precio/corrida_aplicar.py`) antes que pedir allowlist.
- Cambio de comportamiento: NINGUNO en PR-D. El conteo de rechazos sigue como esta; B.4 corrige encima.

**Pruebas.** Golden de equivalencia: fixture con las mismas filas y un mercado que acepta, rechaza y salta; `Resumen` (decisiones, escritas, virtuales, retenidas, saltadas, errores) identico antes y despues del refactor. Entrada real: `correr` (`app/precio/corrida.py`). Verde en master y en PR-D (no es rojo->verde: es la prueba de no-cambio que gatea PR-D).

### B.5 — base de comparacion de la compuerta (punto 5)

`_SQL_MEDIR_PREVIA` (`compuerta_io.py:42-62`) gana tres condiciones para que la base sea "la ultima medicion valida de un dia sin causa o liberado":

1. **Dia sin causa sin soltar, medido en la medicion, no en `precio_retencion`.** El filtro actual por `precio_retencion` (`compuerta_io.py:54-60`) solo cubre dias con decisiones retenidas; en el caso real del salto SIN movimientos el dia del salto deja causa en `precio_compuerta_medicion` pero cero filas en `precio_retencion`, y al dia siguiente ese costo post-salto seria base y la compuerta se abriria. Se AGREGA la exclusion por medicion: la fila base se descarta si su `(platform, fecha, canal)` tiene una fila de `precio_compuerta_medicion` con causa no nula cuya corrida no esta en `precio_compuerta_liberacion` (join por `corrida_id`). El filtro por `precio_retencion` se conserva.
2. La fila base exige cuenta comparable: `d.m_actual IS NOT NULL` (las filas `no_evaluado` dejan de ser base).
3. **Sin corte de ventana.** La busqueda retrocede SIN limite de dias hasta la ultima base valida de dia sin causa sin soltar o liberado; si nunca hubo base valida, esa unidad no compara ese dia (None honesto, sin inventar). Un corte acotado (la propuesta original de 30 dias, muerta por revision) levantaria el freno sin liberacion: con el salto persistente 31 dias sin movimientos, todas las bases recientes tienen causa, sin comparables `armar_deriva` no dispara, la compuerta abre, y ese dia post-salto queda limpio en medicion y pasa a ser base al dia siguiente. Sin corte, los comparables nunca se agotan mientras la causa siga: el dia post-salto solo vuelve a ser base legitima cuando el costo REGRESA a su valor pre-salto (la comparacion contra la base limpia deja de disparar) o el dueno libera la corrida. **Contrato:** ninguna ventana ni vencimiento puede apagar una retencion vigente; mientras exista causa posterior sin liberar, la base conservada es la ultima valida ANTERIOR a esa causa, aunque supere cualquier horizonte.

Se conservan intactos: el respeto a lo liberado y la exclusion `en_promocion`. El nivel de medicion sigue siendo el universo `(platform, fecha, canal)` por que el fusible decide si el dia se aplica o no.

**Pruebas (rojo->verde).** Entrada real: `correr`. Cinco casos con historia dia por dia en base local:

- `test_b5_salto_sin_movimientos`: costo salta en la mayoria comparable un dia SIN decisiones `subir`/`bajar` ni el anterior ni el siguiente; el dia del salto retiene con `insumo_sistemico(costo)` (causa en medicion, sin filas en `precio_retencion`) y el siguiente TAMBIEN retiene contra el dia pre-salto. Rojo en master: el siguiente dia sale `Abierta` porque la base es el dia post-salto.
- `test_b5_dia_previo_sin_datos`: el dia intermedio sale todo `no_evaluado` (sin cuenta); el salto se detecta igual contra la ultima base valida. Rojo en master: ciego.
- `test_b5_no_a_la_venta_durante_retencion`: salto retenido, la publicacion pasa un dia `no_a_la_venta` y vuelve; la base salta el dia sin cuenta y la retencion persiste. Rojo en master: la compuerta se abre sola.
- `test_b5_dia_con_causa_liberada_vuelve_a_ser_base`: el dia con causa que el dueno solto VUELVE a ser base legitima (la exclusion es solo de causa sin soltar). Verde en ambos; fija el contrato de liberacion.
- `test_b5_dia_31_sin_movimientos_no_levanta_el_freno`: salto persistente durante 31 dias sin movimientos ni liberacion: la base sigue siendo el dia limpio pre-salto y la compuerta retiene TODOS los dias; ningun dia post-salto se vuelve base (rojo en el corte acotado de 30 dias: el dia 31 abre sin liberacion y el dia 32 toma el costo alterado como base).

### B.6 — piso de bajada (punto 6)

DOS condiciones activas en cada decision de bajar; cualquiera que dispare frena:

- **Piso contra el precio ACTUAL** (la aceptacion literal): `p_objetivo < p_actual * (1 - precio_bajada_min_pct)` -> `frenado(precio_bajo_piso)` con diagnostico que pide revisar la meta. No depende de historia: cubre el primer dia de una meta y cualquier caso sin referencia.
- **Referencia fija contra el rodeo por escalones**: `app/precio/fuentes.py` gana `referencia_de_precio(conn, listing_id, platform, valid_from)` -> `p_actual` de la PRIMERA decision bajo la meta vigente (desde `valid_from`, la mas antigua con precio no nulo; si no hay, `None`). Con referencia presente, `p_objetivo < p_ref * (1 - precio_bajada_min_pct)` -> el mismo freno. La referencia no baja con cada escalon: dos pasos de 10 % quedan medidos contra el precio del primer dia del goal y el siguiente choca con el piso. El primer dia sin decision previa NO queda sin freno: el piso por precio actual sigue activo y la referencia queda establecida por la propia decision de ese dia (persistida con su `p_actual`), asi que desde el dia siguiente el piso por referencia protege el camino completo.

- Clave nueva `precio_bajada_min_pct` (fraccion, cota `[0.05, 0.50]`, semilla `0.25`), leida en `leer_config` como campo de `ConfigPrecio`.
- El motivo `precio_bajo_piso` entra a `MOTIVOS_FRENADO` (`app/precio/tipos.py:150-159`); el CHECK de `precio_decision` no lista motivos, no lleva migracion.
- "Se pide revisar la meta": los `frenado` ya salen en el aviso de grupo y en `/precios` (punto 3 traduce los textos en su propio hilo).

**Pruebas (rojo->verde).** Puras con entrada real `decidir` (`reglas.py:219`): (a) primer dia de la meta sin referencia historica, objetivo mas de 25 % bajo el precio actual -> `frenado(precio_bajo_piso)` (rojo en master: hoy baja con escalon); (b) objetivo dentro del piso contra precio actual -> baja normal; (c) dos bajadas sucesivas de 10 % hacia un objetivo viejo: la segunda, medida contra la referencia del primer dia, frena (rojo en master: hoy la segunda pasa porque se mide contra el precio ya bajado); (d) precio que subio desde el inicio del goal: el piso por referencia queda mas laxo que el de precio actual y este gobierna (verde en ambos: fija que ninguna de las dos condiciones se apaga sola). E2E con entrada real `correr`: la decision persistida queda `frenado`, cero fila en `precio_cambio`.

### B.7 — costo que cambio desde que se fijo la meta (punto 7)

- **Evidencia temporal correcta.** El ancla NO es la primera decision posterior a `valid_from` (esa ya puede traer un costo movido despues de la siembra). El ancla es la ULTIMA medicion valida ANTERIOR AL INSTANTE DE ALTA de la meta: decision con cuenta (`m_actual` y costo no nulos, misma moneda) con `precio_decision.created_at <= precio_goal.created_at` (ambos TIMESTAMPTZ inmutables, `0039_precio.sql:70,243`) y `decision_date <= valid_from`. Reader propio en `fuentes.py`: `costo_al_fijar(conn, listing_id, platform, goal)`; `_SQL_GOAL_POR_ID` (`corrida.py:451`) pasa a traer tambien `created_at`. El filtro por fecha sola NO basta (hallazgo de revision): una decision del propio dia de alta creada DESPUES de sembrar la meta, con el costo ya movido intradia, cumplia `decision_date <= valid_from` y sustituia el ancla; el freno moria al dia siguiente.
- **Fail-closed al bajar sin base comparable.** Sin ancla (meta nacida el primer dia de vida de la publicacion, o sin decision con cuenta antes de `valid_from`) la bajada NO pasa: `frenado(costo_sin_base)`; no se puede probar que el costo no cambio y no se baja sin esa prueba. La subida no se bloquea.
- Con ancla: `abs(costo_hoy - ancla) / ancla > precio_costo_salto_meta_pct` -> `frenado(costo_cambiado)` con el porcentaje en el diagnostico; solo frena la bajada (la subida la cubre el objetivo).
- Clave nueva `precio_costo_salto_meta_pct` (fraccion, cota `[0.01, 0.50]`, semilla `0.10`), campo de `ConfigPrecio`.
- Motivos `costo_cambiado` y `costo_sin_base` a `MOTIVOS_FRENADO`; sin migracion (el CHECK de `precio_decision` no lista motivos).

**Pruebas (rojo->verde).** Puras con `decidir` y lectura del ancla: (a) ancla anterior al alta y costo de hoy por encima del limite -> `frenado(costo_cambiado)` en bajar (rojo en master: hoy baja); (b) sin ancla comparable -> `frenado(costo_sin_base)` (rojo en master: hoy baja; aqui ya no hay "limite documentado": fail-closed); (c) costo estable -> baja normal; (d) subir con costo cambiado -> sube normal. (e) **Dos corridas consecutivas con cambio intradia** (entrada real `correr`, dos corridas sobre el mismo fixture): meta sembrada antes de la corrida 1, el costo cae intradia antes de decidir: la corrida 1 frena contra el ancla pre-cambio y la corrida 2 del dia siguiente frena contra el MISMO ancla (la decision del dia de alta, creada despues de la meta, queda excluida por `created_at`; rojo en el filtro por fecha sola: el ancla se sustituye y el freno muere). E2E `correr`: decision `frenado(costo_cambiado)` visible y sin escritura.

### B.8 — la senal por trafico caduca (punto 8)

- Clave nueva `precio_trafico_ventana_dias` (entero, cota `[7, 60]`, semilla `28`), campo de `ConfigPrecio`.
- `cambios_previos` (`fuentes.py:370-405`) pasa a traer importes tipados (`precio_antes`/`precio_despues`) en `CambioPrevio` (hoy los lee y los tira).
- `ultima_subida` (misma firma, semantica nueva): (a) si despues de la ultima subida existe una bajada real aplicada (no `sin_efecto`), no hay senal por trafico; (b) la subida debe estar dentro de la ventana (`hoy - ultima_subida <= precio_trafico_ventana_dias`); (c) sin subida que cumpla, `None`.
- Datos recientes: `_trafico` acota post a `(subida, min(hoy-1, subida + ventana_dias)]` y exige que la ventana post alcance dias cercanos a hoy (al menos un dia con exposiciones en los ultimos 7 dias previos a hoy); si no, `sin_dato(evidencia_insuficiente)`.
- Precio no supera el previo: en `construir_lectura_unidad` (`app/precio_mercado_base.py:148-156`), si la senal saldria por trafico y el `p_actual` de la cuenta no supera el `precio_antes` de esa subida, la senal baja a `sin_dato` con submotivo nuevo `precio_no_supera_previo` (se agrega a `SUBMOTIVOS_SIN_DATO`, `tipos.py:161`). Sin senal por trafico, no hay orden de bajar por ese camino.

**Pruebas (rojo->verde).** Pura con entrada real `evaluar_senal`: (a) bajada real posterior a la subida -> senal `sin_dato`, no `perdiendo(trafico)` (rojo en master: hoy senala); (b) subida fuera de ventana -> `sin_dato` (rojo: hoy senala); (c) ventana sin datos recientes -> `sin_dato` (rojo: hoy senala con post acumulado de meses). (d) `p_actual` <= precio previo a la subida -> sin senal (rojo). E2E `correr`: listing con subida vieja no recibe orden de bajar por trafico.

### B.4 — rechazo de la plataforma deja de ser exito (punto 4, sobre PR-D)

En `aplicar_fila` (estructura de D.4):

- Solo `res.estado == "enviado"` suma `escritas`. Con `estado == "error"`, la fila NO se cuenta, y `errores` gana un renglon estructurado `listing=<lid> <platform> <codigo>` (scrub). El codigo queda sellado en `precio_cambio.error_code` como hoy: cada error conserva su codigo.
- Corte por acceso: clasificador puro `es_error_de_acceso(codigo)` con UNA constante `_CODIGOS_ACCESO` (`"% lwa"`, `"% 401"`, `"% 403"`). Ante el primer rechazo clasificado: se corta la aplicacion de la plataforma en esa corrida (las demas decisiones de hoy quedan pendientes para el repaso siguiente; sin retenciones nuevas, sin marcar nada como perdido), un solo renglon de error, y `corte_por_acceso = True` en el acumulador.
- El freno por publicacion ignora esos codigos: `freno_por_error` (`corrida.py:144-170`) construye su `WHERE` desde la MISMA constante (`error_code NOT LIKE`), para que una caida de credenciales de un dia no frene 40 publicaciones por N dias.
- Salida: `resumen.errores` no vacio -> el CLI ya sale 1 (`cli_precio.py:201-202`), sin cambio en el CLI.
- Avisos, una vez al dia (migracion de sellos abajo):
  - `cambio_error`: digest de los renglones de hoy con `estado='error'`, `avisada_at IS NULL`, excluyendo los codigos de huerfanas (`huerfana_*`, que ya tienen su propio aviso). Al enviar con exito, `avisada_at = now()` en esas filas.
  - Cortes de corrida (`corte_errores` del circuito Y corte por acceso): ambos mandan `CorteErroresPrecio` (son el mismo tipo de evento: la corrida se corto) y comparten UN sello de envio EXITOSO por plataforma y dia: `precio_corrida.avisada_corte_at`. La dedupe NO va por retenciones: el corte por acceso no crea retenciones (otro 403 en el repaso duplicaria el aviso) y una retencion existe aunque Telegram haya fallado (el sello impediria reintentar). El sello solo se escribe si `notifica_precio` devolvio `True`; con envio fallido el repaso reintenta. Primera corrida del dia que corta avisa; los repasos no repiten.
  - Ambos ya son urgentes y tienen builder; el productor vive en `avisar_precio` (`precio_avisos.py:349`). Envio fallido queda fail-silent con el sello sin poner: la corrida siguiente reintenta.
- La prueba existente `test_s3_cinco_errores_seguidos_cortan_con_corte_errores` cambia su expectativa a `(0, 0, 2, [5 errores])`: rojo en master y en PR-D, verde en PR-B2 (regla 9 cumplida contra el codigo anterior).

**Pruebas (rojo->verde).** E2E con entrada real `correr` y mercado que rechaza con acuse `PATCH <ruta> 400`: escritas solo cuenta `enviado`, `errores` trae los codigos, `precio_corrida.errores > 0`, `main_precio` (entrada real del CLI, con clientes inyectados como hoy) sale 1 y el aviso `cambio_error` sale una vez aunque la corrida se repase dos veces el mismo dia. E2E de corte: acuse `PATCH <ruta> 403` en la primera fila -> el mercado solo recibe UNA escritura, el resto queda pendiente, `freno_por_error` no cuenta ese dia (prueba directa de `freno_por_error` con la constante), aviso de corte una vez al dia. Dos escenarios del sello de corte: (i) corte con aviso enviado por la manana + repaso con segundo 403 -> NO repite (sello puesto); (ii) corte con Telegram caido -> sello sin poner -> el repaso reintenta y sella al lograrlo.

### B.9 — reversa interrumpida se resuelve (punto 9)

- `cerrar_huerfanas` (`cambios.py:577-608`) pasa a incluir reversas `pendiente` (`es_reversa = true`). La fila de reversa guarda `precio_antes` = vivo de origen (donde estaba al revertir, ej. el precio post-cambio) y `precio_despues` = objetivo de la reversa (el `precio_antes` del cambio original; ver `_insertar` de `_revertir_fila`, `cambios.py:455-471`). La regla de sellado compara el vivo contra ESOS dos campos: vivo == reversa.`precio_despues` -> la reversa SI entro -> sello `enviado` + `confirmado(lectura_viva)`; vivo == reversa.`precio_antes` -> la reversa NO entro (el cambio original sigue vigente) -> sello `error(reversa_sin_patch)`, el dueno decide si se re-intenta (no se re-lanza solo); otro vivo -> `error(reversa_vivo_otro)`, aviso. La publicacion deja de quedar bloqueada en los tres casos (la fila ya no esta `pendiente`).
- Salud: `_SQL_HUERFANAS_PRECIO` (`api_precios.py:46-52`) pierde `NOT es_reversa` para contar tambien reversas abiertas.
- Aviso: `resumen.huerfanas` de la corrida incluye estas filas; el aviso `huerfana_sin_patch` existente (`avisar_precio`) las cubre sin cambios.
- Sin migracion: no hay esquema nuevo; los codigos de error son datos.

**Pruebas (rojo->verde).** E2E con entrada real `correr`: fixture con la reversa `pendiente` de una subida original de precio 100 a 110 (la fila de reversa guarda `precio_antes = 110` y `precio_despues = 100`) y mercado cuyo `estado_vivo` devuelve 100: la reversa queda `enviado`+`confirmado`, la publicacion acepta un cambio nuevo en la misma corrida y la salud cuenta cero abiertas (rojo en master: sigue `pendiente` para siempre y bloquea). Segunda prueba: vivo == 110 -> `error(reversa_sin_patch)` sin confirmar por error (fija el mapeo: ver 110 NO confirma la reversa; replica el escenario de `test_revertir_flujo_enviado`, `tests/test_precio_write.py:372`). Tercera: otro vivo -> `error(reversa_vivo_otro)` con aviso.

### B.10 — dias perdidos con aviso (punto 10)

- Espera por precios faltantes: `precio_sin_observar` entra a `MOTIVOS_INSUMO_ATRASADO` (`compuerta.py:78`). `ESPERA_INSUMOS_HASTA` y la regla de mayoria no cambian. (`fx_desactualizado` no entra al motivo de espera: con la aritmetica nueva de abajo la tasa del lunes post-feriado es valida; esperar seria ciego.)
- **El limite de fx cambia de aritmetica, no solo se mide y avisa.** Contar dias calendario no cumple la aceptacion (feriado mexicano mas fin de semana): con ultima tasa el jueves previo y corrida el lunes siguiente, el hueco feriado+fin de semana son 4 dias calendario contra un limite de 3 y el universo entero sale `no_evaluado(fx_desactualizado)`: el caso real del 28-dic. El limite pasa a **dias habiles de Mexico** con `dias_habiles_mx`. Consumidores de `fx_max_dias`, todos, y juntos en el mismo PR: la definicion (`estimacion_universo.py:72,97-104`), el hilo al contexto (`estimacion_siembra.py:234-260,327`), la decision (`estimacion_insumos.resolver_fx:570-600`, hoy `(fecha - rate_date).days > max_dias`) y la muestra de envio (`envio_muestras.py:64,131`, la pasa a SQL). El campo `Universo.fx_max_dias` queda como marca de QUE universos tienen limite (`None` = sin limite) y el valor numerico viene de la clave nueva `precio_fx_max_dias_habiles` (entero, cota `[1, 10]`, semilla `3`), leida fail-closed por quien arma el contexto y pasada como `max_dias` a ambos consumidores. Con 3 dias habiles, del jueves previo al lunes post-feriado hay 1 dia habil: el caso real deja de disparar y el 4 de enero tampoco.
- Aviso de cobertura (mas de la mitad de lo a la venta sin evaluar por insumo):
  - La corrida, despues de decidir y con `a_la_venta(conn, mercado, hoy)` ya disponible, cuenta las publicaciones a la venta que quedaron `no_evaluado` con motivo de insumo (`oferta_desactualizada`, `valoracion_desactualizada`, `precio_sin_observar`, `fx_desactualizado`, `envio_sin_historia`) y el total a la venta. Si la fraccion supera la clave nueva `precio_aviso_cobertura_frac` (fraccion, cota `[0.10, 0.90]`, semilla `0.50`), el `Resumen` carga el conteo (`cobertura_insumo`).
  - `avisar_precio` manda un aviso de grupo nuevo (familia `GrupoPrecio` existente, tipo `no_evaluado`) una vez al dia, con sello `precio_corrida.avisada_insumo_at` (migracion de sellos abajo): la primera corrida del dia que supera el umbral avisa; los repasos no repiten.
- Feriado mexicano mas fin de semana: funcion pura `dias_habiles_mx(desde, hasta)` (fin de semana + tabla corta de feriados fijos de Mexico, documentada), con DOS usos: la aritmetica del limite de fx (arriba) y el aviso de cobertura, que no cuenta como "sin evaluar" los dias sin corrida ni insumo posible. No cambia el dia con que decide el motor (sigue UTC).
- **Pruebas del limite fx (rojo->verde).** Pura con entrada real `resolver_fx`: ventana con feriado (viernes) + fin de semana, tasa del jueves previo -> NO sale `fx_desactualizado` (rojo en master: hoy 4 dias calendario > 3 la rechaza); tasa de 4 dias habiles -> si sale. Muestra con entrada real de `envio_muestras`: la misma ventana acepta la tasa en el SQL de cargos (rojo: hoy la rechaza). E2E sintetico con entrada real `correr`: dia post-feriado con el universo entero evaluable y cero `no_evaluado(fx_desactualizado)`, reproduccion del caso de las 74 publicaciones con datos del fixture (sinteticos, sin datos privados). El censo de solo lectura por universo y dia (`no_evaluado(fx_desactualizado)` de la ultima ventana) queda como evidencia del PR para dimensionar el cambio, no como condicion.

**Pruebas (rojo->verde).** Pura con entrada real `insumo_atrasado`: lote mayoritario con `precio_sin_observar` antes de 21:00 -> espera (rojo en master: decide con lo que haya). `dias_habiles_mx`: ventana con feriado (1 de enero) mas fin de semana -> conteo correcto (prueba nueva, sin rojo: comportamiento nuevo). E2E `correr`: dia con la mitad a la venta en `no_evaluado(fx_desactualizado)` -> `Resumen.cobertura_insumo` supera el umbral, el aviso sale una vez y el repaso no repite (rojo en master: no hay aviso). Y el caso de la ventana real: feriado + fin de semana -> lunes con aviso y sin estado atorado.

### Migraciones con reversa (probadas en copia)

Una sola migracion de sellos para B (numerada al crear el PR), con reversa en el patron del repo (`*_reversa_*`):

- `ALTER TABLE precio_cambio ADD COLUMN avisada_at TIMESTAMPTZ` con `COMMENT ON COLUMN` (sello de aviso de B.4).
- `ALTER TABLE precio_corrida ADD COLUMN avisada_insumo_at TIMESTAMPTZ` y `ADD COLUMN avisada_corte_at TIMESTAMPTZ` con `COMMENT ON COLUMN` (sello del aviso de cobertura de B.10 y sello de envio exitoso de los cortes de B.4).
- Reversa: `DROP COLUMN` de las tres. Las columnas son opcionales y sin default: el forward es seguro con la app vieja en produccion (patron `NULL` sin not-null).
- Prueba en copia: contra la base local de pruebas (`ORBIT_TEST_DSN`), forward + reversa + forward sobre el esquema de `tests/test_schema.py`, y una corrida de `correr` tras el forward. Las `*_reversa_*` no van en deploy (patron del repo).

Migracion del punto 12 (PR-12, se mergea cuando toque el despliegue):

- Suelta y vuelve a crear `precio_goal_banda` con el tope nuevo (`0.65`), y actualiza el `COMMENT ON COLUMN precio_goal.margen_goal_pct`. El minimo `0.10` no cambia.
- Reversa: restaura el CHECK `0.60`. Es fail-safe: con cualquier fila por encima de 0.60 la reversa falla (y debe fallar); probada en copia con y sin filas de prueba por encima del tope viejo.
- Numeracion y no-re-ejecutabilidad segun el patron vigente de `migrations/`.

### Configuracion y semillas

Semillas por el camino unico de config (`app/config_write.py` crea la `config_version` nueva; sin SQL crudo):

| Clave | Punto | Tipo/cota | Semilla |
|---|---|---|---|
| `precio_bajada_min_pct` | 6 | fraccion `[0.05, 0.50]` | `0.25` |
| `precio_costo_salto_meta_pct` | 7 | fraccion `[0.01, 0.50]` | `0.10` |
| `precio_trafico_ventana_dias` | 8 | entero `[7, 60]` | `28` |
| `precio_aviso_cobertura_frac` | 10 | fraccion `[0.10, 0.90]` | `0.50` |
| `precio_fx_max_dias_habiles` | 10 | entero `[1, 10]` | `3` (dias habiles MX; cambia la aritmetica, no el intento) |
| `precio_goal_max_pct` (unica existente que cambia) | 12 | `0.60` -> `0.65` | — |

El orden de despliegue respeta la dependencia: la config nueva se siembra en el despliegue de su PR (B1/B2), y el tope `0.65` junto con la migracion del CHECK en PR-12. `precio_modo_global` no se toca en ninguna siembra.

### Comparacion antes/despues con diferencia cero

- Cuenta del precio: el comparador de D.2 (todas las metas vigentes, `p_estrella` viejo vs nuevo, igualdad exacta) corre antes del merge de PR-D sobre base local y en produccion antes y despues del despliegue de D. Diferencia esperada: cero.
- Comportamiento de la corrida: golden de D.4 (`Resumen` completo identico sobre el mismo fixture). El unico cambio intencional de conteos es B.4 (rechazos dejan de ser escritas), con su prueba rojo->verde como evidencia del antes/despues.
- Metas (punto 12): la ceremonia no cambia la cuenta, cambia el goal; la validacion es que la corrida siguiente (o simulada en copia) sale `mantener(en_tolerancia)` para las metas nuevas.

### Ceremonia y reversa del punto 12

Precondiciones: A, B y D ya desplegadas y comprobadas; cuentas del dia (decisiones con `m_actual` de la ultima corrida); ventana UTC fuera de los bloques de despliegue del encargo; PR-12 (CHECK `0.65` + `precio_goal_max_pct = 0.65`) ya en produccion.

1. **Foto (antes de tocar nada).** `SELECT` de solo lectura de las metas vigentes de `amazon_mx` y `amazon_us` (`listing_id`, `platform`, `margen_goal_pct`, `mode`, `valid_from`, `go_literal` como literal ceremonial, `created_at`). Se guarda fuera del repo (directorio de artifacts de la sesion y copia en el servidor); el archivo NUNCA se sube a git.
2. **CSV de metas nuevas.** Solo publicaciones con cuenta valida y reciente: decision del dia con `m_actual` no nulo de la ultima corrida de la plataforma. La meta nueva es el margen de hoy redondeado a dos decimales (escala del tool). Exclusiones listadas con conteos y motivo (para el reporte): sin decision hoy, `m_actual` nulo, meta nueva fuera de banda (`< 0.10`), sin referencia utilizable. Esas conservan su meta; los puntos 6 y 7 las protegen si vuelven. OJO de re-decision: `_decidir_pendientes` (`corrida.py:346-353`) excluye por `listing_id` toda publicacion ya decidida hoy, sin importar que el goal cambie; los repasos del MISMO dia no re-evaluan una meta sembrada a media tarde. Por eso la prueba de aceptacion es la copia re-decidible del paso 6.
3. **Dos pasadas por modo.** El tool aplica un modo por corrida: el CSV se parte por el modo vigente de cada meta (viene de la foto). Pasada `--mode live` con `--acepto-mutacion-real --huella H --go "GO-PRECIOS-01-METAS-2027-01"` (el go literal autorizado por la decision del punto 12); pasada `--mode shadow` con `--acepto-mutacion-real --huella H` sin go. Filtro explicito `platform IN (amazon_mx, amazon_us)`: MeLi jamas entra al CSV.
4. **Dry-run primero.** Cada pasada corre sin `--acepto-mutacion-real` y deja la huella; se contrasta el conteo contra el CSV. Bloqueos `salto_mayor_25` se confirman por listing con `--confirmar-salto` (esperado cerca de cero: con meta = margen de hoy, el objetivo cae sobre el precio actual). Cualquier conteo distinto aborta y se re-correre el dry-run.
5. **CSV de retorno generados y probados ANTES de mutar (reversa preparada, regla 7).** La foto NO es un CSV directo: `_filas_csv` (`tools/precio_goal.py:137-140`) exige `goal_pct` y `fraccion_desde_porcentaje` (`goals_write.py:115-116`) va en por ciento con dos decimales (`30.00`); pegar la fraccion almacenada (`0.3000`) se malinterpretaria. Con la foto se generan, por modo, los CSV de retorno de las filas afectadas con cabecera `listing_id,platform,goal_pct` y el margen multiplicado por 100 con dos decimales, y se PRUEBAN con dry-run (huella) en la copia antes de la ceremonia de ida.
6. **Validacion en copia con dia re-decidible.** En la copia del MISMO dia ninguna meta nueva se re-evalua (filtro por `listing_id` de `_decidir_pendientes`). La copia se prepara con un dia SIN decisiones previas para las publicaciones afectadas (dia siguiente sintetico, con insumos equivalentes) y se corre `correr` con mercado simulado que no escribe: las publicaciones con meta nueva salen `mantener(en_tolerancia)` y ninguna pide subir ni bajar, cada una con su decision ligada al `goal_id` sembrado. Las que conservan meta vieja se comportan como hoy. El regreso (CSV de retorno del paso 5) se valida igual en la copia antes de necesitarlo.
7. **Produccion: sembrado y shadow, sin espera ni compuerta.** La aceptacion ("salen en tolerancia y nadie pide subir ni bajar") la declara la corrida simulada sobre copia del paso 6, expresamente autorizada por el encargo. En produccion solo se comprueba: el conteo sembrado contra el dry-run (`SELECT` de conteo por plataforma y modo) y que el modo de cada meta sembrada es el que tenia (shadow). Las decisiones que la corrida real produzca despues son observacion natural del despliegue, no una compuerta: nada espera al dia siguiente y ninguna validacion se retiene por ellas.
8. **Reversa.** Los CSV de retorno del paso 5 (generados y con dry-run probado antes de la ida) son el camino de regreso: dos pasadas con el tool y un go literal nuevo del dueno (la reversa de metas es un cambio de metas, no un mecanismo nuevo). Si la migracion del CHECK se revierte, va primero la reversa de config y el CHECK viejo solo re-entra cuando ninguna fila supere `0.60` (la reversa de la migracion ya lo garantiza al fallar).

### Validacion de simbolos muertos (alcance exacto)

Post-borrado de D.5, para cada simbolo de la lista (`miembro_que_manda`, `evaluar_cohorte`, `LecturaCohorte`, `modo_de`, `CotizacionVerificada`, `TasaFx` de `app/precio/tipos.py`, `leer_positivo`, `validar_freno_dias_error`, `flanco_umbral`):

```
rg -n "\b<simbolo>\b" app tools verify scripts .cursor tests
rg -n "\b<simbolo>\b" tools/despliegue/crontab-orbit.txt docs/DEPLOY.md
```

Esperado: cero hits. Exclusiones declaradas: `docs/evidencia/` y `docs/superpowers/` (historial congelado de decisiones; el `verificar_config.py` de evidencia que importa `validar_freno_dias_error` no se ejecuta). Para `TasaFx` la busqueda se acota a `app/precio/tipos.py` (la de `app/fx.py` vive). El barrido queda pegado como evidencia en el PR de D.5.

## Matriz de fallos

Convencion: "transitorio se reintenta" significa reintento del propio cliente o de la corrida/repaso siguiente; "acceso rechazado detiene" significa corte sin marcar datos como perdidos (la fila conserva su estado factual y su codigo; nada se borra ni se cierra por la fuerza). El dia que decide el motor sigue siendo UTC; cambiar de modo y cerrar el dia no dejan estados atorados en ninguna fila.

### Frontera 1: escritura de precio a Amazon (PATCH Listings)

- **Nivel de medicion y por que.** La fila `precio_cambio` (estado + `error_code` + sello): es el registro auditable por escritura y de ahi comen el conteo de la corrida y la salud de la pantalla.
- **Timeout.** El cliente usa timeout de 30 s; el timeout llega como excepcion -> `_escribir_y_sellar` sella `error` con `PATCH <ruta> excepcion:<Clase>`. Sin reintento automatico (una escritura repetida a ciegas es peor que un error); la decision queda con su fila y no se reintenta el mismo dia (el pendiente excluye decisiones con cambio existente). Recuperacion: decision nueva al dia siguiente o reversa manual. Prueba: e2e `correr` con mercado que tarda y lanza.
- **429.** Un reintento del cliente honrando `Retry-After`; agotado, acuse `PATCH <ruta> 429` -> fila `error`. Con B.4 entra a `errores`, aviso una vez al dia, y el cortacircuito avanza. Prueba: `correr` con mercado que devuelve 429 y luego 400.
- **500.** Sin reintento del cliente (patron documentado); fila `error` con el status. Igual camino que 429 a partir del sello. Prueba: mismo e2e con 500.
- **401/403.** 401: un refresh de token forzado y un reintento; si vuelve a fallar, acuse `lwa`/`401`. 403: sin reintento. Ambos clasifican como acceso en B.4: corte al primer rechazo, un renglon de error, aviso `corte_errores`/`corrida` una vez al dia, y NO cuentan para `freno_por_error`. Nada se marca como perdido. Prueba: e2e de corte con acuse 403 (una sola escritura al mercado).
- **Respuesta vacia o incompleta.** Sin `submissionId` o sin `status=ACCEPTED`, el acuse no esta aceptado (`precio_write.py:178-190`) -> fila `error`. JSON no parseable -> lo mismo. Prueba: mercado que responde 200 sin cuerpo util.
- **Dependencia apagada.** Sin token (LWA caido) -> `lwa` -> corte por acceso. Prueba: cliente con token que falla.
- **Cambio de modo a mitad.** `_modo_releido` por fila (E.2, se conserva en D.3): si el universo bajo a `off`/`shadow`, la fila retiene con causa `apagador` y no se escribe.
- **Cierre de dia.** La corrida es por dia UTC; al dia siguiente las decisiones nuevas mandan. Una corrida `abierta` vieja se marca `abortada` al abrir la siguiente (`corrida.py:621-632`).
- **Reinicio a la mitad.** La fila `pendiente` es durable antes del PATCH (S5); a la muerte queda huerfana visible por el indice unico de abierto; `cerrar_huerfanas` la resuelve al arrancar (y con B.9 tambien las reversas). El claim `precio:<platform>` tiene TTL y latido. Pruebas: `test_s3_repaso*` existentes + B.9.

### Frontera 2: escritura a Mercado Libre (PUT, mismo protocolo de Acuse)

- **Nivel.** La misma fila `precio_cambio` (el motor es agnostico por el puerto `Mercado`).
- **Hoy es inalcanzable:** `precio_modo_global=shadow` y ningun universo de precios de MeLi en `live`; ninguna fila llega a escribirse. La matriz define la conducta para cuando eso cambie: timeout -> excepcion -> fila `error` (codigo `PUT <ruta> red`), 429/5xx -> acuse con status -> `error`, 401/403 -> corte por acceso con la misma constante, vacio -> no aceptado -> `error`. El corte por acceso y el conteo de B.4 son del nucleo (`corrida.py`), no de Amazon.
- **Pruebas.** Las de `test_precio_write.py` con el adaptador MeLi simulado; el corte por acceso se prueba en el nucleo con acuses de ambas plataformas.

### Frontera 3: lectura de precio vivo (Pricing GET)

- **Nivel.** La decision/accion por publicacion (saltar o error por fila), no la corrida.
- **Timeout / no-200 / no-JSON.** `PrecioVivoAusente`: en `aplicar` la fila no llega a nacer y la decision queda pendiente (repaso siguiente la reintenta); en reversa es `saltado(sin_precio_vivo)`. La lectura competitiva es respaldo vacio y nunca bloquea (`precio_write.py:95-154`).
- **429 en lectura.** El cubo de cuota (0.5/s compartido) modula; sin reintento extra. Respuesta vacia -> `PrecioVivoAusente` (nunca un precio supuesto, regla 3).
- **Dependencia apagada.** Pricing caido: todas las unidades quedan pendientes/saltadas con log; la corrida cierra normal con `escritas=0`. Pruebas: `test_precio_write.py` existentes (lector no-200).
- **Cambio de modo / cierre de dia / reinicio.** Sin estado propio: la lectura no persiste nada; el reinicio re-lee al reintentar.

### Frontera 4: lectura de config (`config_version`)

- **Nivel.** La corrida entera (fail-closed) y la pantalla (fail-open), como hoy.
- **Falta la fila.** `correr` levanta `ConfigInvalida` -> CLI sale 2 y aviso `corrida_fallida` (`cli_precio.py:183-188`). La pantalla muestra modos `None` sin exigir.
- **Clave invalida o fuera de cota.** `ValueError` que nombra la clave; con D.3, una sola banda y un solo lector la validan. Config invalida en la re-lectura por fila -> `off` (fail-closed en `_modo_releido`, se conserva).
- **Cambio de modo a mitad.** Por fila: apagador retiene con `apagador`. La siembra de claves nuevas de este plan no toca modos.
- **Pruebas.** `test_precio_corrida.py` de config invalida (existen) + candado de D.3.

### Frontera 5: insumos del dia (estimacion: oferta, valoracion, fx, fees, envio)

Pieza vecina: los jobs de estimacion/costos/catalogo. Nivel de medicion: la decision del dia por publicacion.

- **Insumo sin llegar.** Motivo honesto (`oferta_desactualizada`, `valoracion_desactualizada`, `precio_sin_observar`, `fx_desactualizado`); con B.10 la mayoria con `precio_sin_observar` espera hasta 21:00 y el repaso decide con lo que haya; la cobertura con mas de la mitad a la venta sin evaluar avisa una vez al dia.
- **Tasa de fx tras feriado+fin de semana.** El limite corre en dias habiles MX (`precio_fx_max_dias_habiles`, semilla 3): la tasa del jueves previo sigue valida el lunes (1 dia habil); una tasa de verdad vieja (4 habiles) sigue saliendo `fx_desactualizado` y entra al conteo del aviso de cobertura.
- **Job vecino apagado (estimacion no corrio).** Todo el dia sale `no_evaluado` con su motivo; con B.10 avisa; sin estados atorados: el dia siguiente con insumo decide normal.
- **Respuesta vacia o incompleta del lector.** El lector entrega motivo (regla 3); nunca un escenario supuesto. Con D.2 el mismo contrato sirve a `_referencia`.
- **Feriado mas fin de semana.** `dias_habiles_mx` gobierna el limite de fx y evita contar dias sin corrida como perdidos en el aviso; la ventana de prueba incluye 1 de enero + fin de semana.
- **Pruebas.** `insumo_atrasado` (pura), `resolver_fx` y `envio_muestras` con ventana feriado+finde (rojo->verde), e2e `correr` del aviso de cobertura y del dia post-feriado, `dias_habiles_mx`.

### Frontera 6: compuerta y liberacion (pieza vecina: el dueno suelta)

- **Nivel.** La corrida retenida (`precio_compuerta_medicion` con causa) y la liberacion (`precio_compuerta_liberacion`).
- **Retencion sin nadie que suelte.** Estado visible: `/precios` la muestra y el boton suelta; `liberar` es idempotente y sin medicion con causa levanta `CorridaSinRetencion` (409). Con B.5 la base ignora los dias con causa sin soltar, asi que la retencion no se "desgasta" ni se rodea.
- **Corte por errores (`corte_errores`) y apagador.** No se sueltan: no son estado, se reintentan solos en la corrida siguiente (contrato vigente de `liberaciones.py`).
- **Cierre de dia / reinicio.** La medicion es por corrida; el dia siguiente evalua de nuevo. Reinicio a mitad de corrida: la medicion ya insertada queda; la siguiente corrida inserta otra fila (append-only) sin duplicar decision.
- **Pruebas.** `test_precio_corrida.py` de liberacion (existen) + B.5 (tres casos nuevos).

### Frontera 7: avisos Telegram (pieza vecina)

- **Nivel.** El aviso (familia tipada) con su sello diario.
- **Timeout / fallo de transporte.** `notifica_precio` jamas levanta (warning con scrub, `False`); el sello (`avisada_at` / primera corrida del dia) solo se pone si el envio salio: la corrida siguiente reintenta. Nunca duplica el mismo dia con sello puesto.
- **Canal deshabilitado.** Devuelve `True` sin enviar (contrato vigente); el sello se pone y no se reintenta (es estado, no perdida).
- **Aviso incompleto.** El digest lista los renglones con codigo; sin renglones no hay aviso.
- **Pruebas.** `test_precio_pantalla.py`/avisos existentes + B.4 y B.10 (una vez al dia, dos corridas).

### Frontera 8: base de datos (transacciones, locks, reinicio)

- **Nivel.** Por bloque: cada sello/retencion confirma al salir (autocommit + `with conn.transaction()`).
- **Muerte a mitad.** Lo confirmado dura; lo no confirmado no existe; las huerfanas se resuelven al arrancar (S5 + B.9). El claim con TTL vence solo y el latido lo renueva mientras hay vida.
- **Pyschopg.Error.** Propaga (la corrida muere, aviso `corrida_fallida`, la siguiente corrida reabre); nunca se traga.
- **Pruebas.** Las de S5/cortacircuito existentes; B.9 suma las de reversa.

## Resumen de pruebas rojo->verde (entrada real)

| Punto | Prueba | Entrada real | Rojo en | Verde en |
|---|---|---|---|---|
| 4 | rechazo no cuenta escrita; errores, salida 1, aviso 1/dia | `correr`, `main_precio` | master (hoy `(5,0,2,[])`) | PR-B2 |
| 4 | corte al primer 401/403 sin freno por publicacion | `correr`, `freno_por_error` | master (no existe) | PR-B2 |
| 5 | salto sin movimientos / dia sin datos / no_a_la_venta / dia liberado vuelve a base / dia 31 sin movimientos | `correr` | master (compuerta ciega) | PR-B1 |
| 6 | piso contra precio actual Y contra referencia fija; escalones no rodeadan; primer dia con freno | `decidir`, `correr` | master (hoy baja) | PR-B1 |
| 7 | costo cambiado desde la meta frena la bajada; sin ancla fail-closed; dos corridas con cambio intradia | `decidir`, `correr` | master (hoy baja) | PR-B1 |
| 8 | trafico caduca: bajada posterior, ventana, datos recientes, precio | `evaluar_senal`, `correr` | master (senala hoy) | PR-B1 |
| 9 | reversa `pendiente` se resuelve con el vivo, salud y aviso | `correr` | master (atorada) | PR-B2 |
| 10 | espera por `precio_sin_observar`; aviso de cobertura 1/dia; fx en dias habiles | `insumo_atrasado`, `resolver_fx`, `correr` | master (no espera, no avisa, fx caduca en finde) | PR-B2 |
| 12 | ceremonia validada en copia: `en_tolerancia`, cero pedidos de movimiento | `correr` sobre copia | — (fase 4) | fase 4 |
| 13 | direccion unica, un lector de config, simbolos fuera | candados `test_architecture` | master (hoy acoplado) | PR-D |

Las pruebas de no-cambio (equivalencia de D.2 y D.4) son verdes en master y gatean sus PRs por construccion.

## Riesgos y notas

- **No silenciar rechazos transitorios:** un 400 puntual deja de ser "exito" y entra al conteo de errores: la salida diaria puede pasar de 0 a 1 sin que cambie nada real ese dia. Es el cambio pedido; el aviso lo explica.
- **Prueba que fija `(5, 0, 2, [])`:** se reescribe con su historia en el mensaje (regla 9).
- **Reproceso del mismo dia:** una decision con cambio en `error` no se reintenta el mismo dia (evita escrituras a ciegas); el repaso del dia siguiente decide de nuevo. Se documenta en el PR de B2.
- **Tamano:** si `corrida.py` no cabe en 900 lineas con B encima, el executor sale a modulo nuevo antes que tocar el allowlist del presupuesto.
- **Pendiente de datos:** el caso real del punto 5 (los dos dias de la auditoria) se confirma con `SELECT` de solo lectura al implementar; si el dato contradice el mecanismo, el PR lo documenta antes de programar. El censo fx del punto 10 es evidencia del PR (dimensiona el cambio), no condicion: la decision de aritmetica en dias habiles ya esta tomada y probada en el plan.
