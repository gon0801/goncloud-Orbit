# AUTO-05: presupuestos automáticos

Estado: diseño y prototipo desechable. No autoriza implementación, migraciones ni activación `live`. Los umbrales del prototipo son datos de ejemplo, no configuración recomendada.

## Resultado propuesto

Orbit redistribuirá presupuesto diario entre campañas Amazon Sponsored Products de un mismo grupo y moneda. La primera versión moverá un solo par donante/receptora por grupo y evidencia. Conservará el total al centavo y no convertirá MXN y USD.

El cambio del total y el pacing son operaciones separadas. El cambio del total exige destinos y autorización explícitos. El pacing usa gasto y tiempo, nunca ACoS intradía. Permanece en `shadow` hasta comprobar una fuente fresca y la ausencia de otro escritor.

La primera activación `live` será para un grupo explícito. No incluye MeLi, reparto proporcional, múltiples transferencias por evidencia ni pacing automático.

## Lo que ya existe

- TEMPORADA propone montos absolutos por campaña y una persona los aplica (`app/optimizer/temporada_presupuesto.py:148`).
- El ajuste manual exige token, actor, huella y `APLICAR AJUSTE` (`app/api_write.py:642`, `app/api_write.py:711`). Guarda intención antes del PUT, serializa por campaña/campo y confirma con readback (`app/apply_ajustes.py:285`, `app/apply_ajustes.py:438`).
- `campana_ajuste` pertenece a `app_admin` (`migrations/0067_bids02_campana_ajuste.sql:114`). El motor no debe usar esa credencial ni fingir el literal humano.
- `decision_kind` ya incluye `budget` (`migrations/0001_initial.sql:40`). `decision` admite campaña, importes y moneda (`migrations/0001_initial.sql:846`). `app_decide` ya escribe decisiones e `apply_attempt` (`migrations/0002_apply.sql:682`).
- `apply_estados.decidir` ya concentra las transiciones ante fallos externos (`app/apply_estados.py:1`).
- El grupo real se obtiene de `campana_grupo_rol`, nunca del nombre (`migrations/0018_fabrica_campanas.sql:96`). Una campaña pertenece a lo sumo a un grupo.
- `campana_grupo.target_acos_pct` quedó congelado al crear el grupo. No es una segunda fuente de meta vigente. AUTO-05 resolverá la meta por la cascada actual y la congelará en los insumos.
- El presupuesto y los días topados ya tienen lectura común (`app/lecturas_historia.py:392`, `app/optimizer/temporada_presupuesto.py:42`). Las métricas son append-only (`migrations/0001_initial.sql:288`).
- AMS/Stream no está integrado en `app/`. El diseño existente lo reserva para gasto y alertas, no ACoS intradía, y advierte el conflicto con dayparting (`docs/traspaso/ADS_OPTIMIZER_V2_DESIGN.md:130`).

## Tres operaciones

### Redistribución

Mueve un importe exacto entre dos campañas del mismo grupo y moneda. El total objetivo no cambia. No necesita una autorización de aumento del total porque no lo aumenta.

### Cambio del total

Es otro tipo de lote. Exige actor, grupo, moneda, revisiones base, destinos absolutos, total exacto y vencimiento. No se deduce de una campaña topada, una cuota de API, una conversión de moneda o un residuo de redondeo. No hay reparto proporcional automático en la primera versión.

### Pacing

Es un freno por campaña basado en gasto acumulado, moneda, día del perfil y hora de observación. Solo puede reducir. No entrega el recorte a otra campaña. Usa el presupuesto confirmado al abrir el día, no el resultado de su reducción anterior. Restaurar presupuesto es otra acción auditable, nunca un efecto de apagar el controlador.

## Forma de datos

Los nombres siguientes describen el dominio. No exigen copiar las clases del prototipo.

```text
Dinero
  valor: Decimal en centavos
  moneda: MXN | USD

CampanaBase
  campana_id, grupo_id, plataforma
  presupuesto: Dinero | None
  config_observation_id, revision, estado
  dueño_del_campo

EvidenciaMadura
  campana_id, moneda
  ventana_inicio, ventana_fin, observed_at
  dias_topada: int | None
  utilizacion: Decimal | None
  gasto, venta_atribuida: Dinero | None
  pedidos: int | None
  acos, target_acos: Decimal | None
  contenido_canonico

CambioPresupuesto
  campana_id
  antes, despues: Dinero
  config_observation_id

LotePresupuesto
  lote_id, tipo: redistribucion | cambio_total | pacing | reversa
  grupo_id, moneda, modo_origen
  evidencia_sha256
  cambios: tupla[CambioPresupuesto]
  total_antes, total_despues: Dinero
  autorizacion_total: referencia | None

GastoIntradia
  campana_id, dia_perfil
  gasto: Dinero | None
  observed_at, zona_horaria
```

`Dinero` impide sumar importes de monedas distintas. `None` representa dato desconocido. No hay `float`.

La clave de evidencia incluye ventana, valores, cobertura, metas y versión de política. No incluye revisiones de presupuesto ni `observed_at` por sí solo. Una ingesta idéntica no crea evidencia nueva; una corrección de valores sí. Las revisiones base y destinos sí forman parte de la huella de escritura.

## Propiedad y permisos

| Rol | Puede hacer | No puede hacer |
|---|---|---|
| `app_admin` | Configurar política y límites. Aplicar ajustes manuales. Autorizar total o reversa | Convertir una propuesta TEMPORADA en autorización automática |
| `app_decide` | Crear `decision(kind='budget')`, lotes e `apply_attempt`. Aplicar decisiones nacidas `live` por el camino del motor | Insertar en `campana_ajuste`, usar el literal humano o cambiar límites |
| `app_ingest` | Insertar observaciones de configuración y métricas | Crear o confirmar decisiones |
| `app_read` | Leer planes, evidencia, estados y resultados | Escribir |

`app/apply_ajustes.py` conserva un solo núcleo de mutación del presupuesto de campaña. La entrada manual seguirá usando `campana_ajuste`. Una entrada nueva para `decision(kind='budget')` usará el mismo candado campaña/presupuesto, PUT de un campo, readback y conciliación. No llamará a la función que exige `APLICAR AJUSTE`; se extraerá el núcleo común dentro de ese módulo.

El ajuste manual y el automático tendrán ledgers de origen distintos. La comprobación de orden posterior consultará ambos. Una orden posterior de cualquier origen invalida la anterior. Amazon sigue siendo la fuente del valor vigente.

## Persistencia conceptual

Una tabla de lote congelará grupo, moneda, evidencia, modo de origen, totales y autorización. Las decisiones por campaña usarán `decision(kind='budget')` y una referencia al lote. Los intentos y confirmaciones usarán el ledger existente.

El estado del lote se deriva de sus decisiones e intentos. No se duplica en una columna mutable:

- Sin intentos y base inválida: `invalidado`. Se puede replanificar con revisiones frescas.
- Con cualquier intento y sin desenlace completo: abierto, incierto o pendiente de compensación.
- Con todas las decisiones confirmadas: `confirmado`.
- Con una reversa confirmada de los efectos: `revertido` o `compensado`.

La evidencia queda consumida en el primer intento `live`, incluso si termina en rechazo o duda. Una invalidación sin intentos no la consume. Cualquier lote no terminal bloquea otro lote del grupo, aunque llegue evidencia nueva.

Una fila creada en `live` es la liberación. El aplicador exige esa fila y vuelve a resolver el modo vigente. Un plan calculado en `shadow` no se ejecuta al cambiar de modo, aunque su contenido sea idéntico.

## Política de redistribución

1. El grupo debe existir en `campana_grupo_rol`, tener una sola plataforma/moneda y estar habilitado para AUTO-05. Campañas sin grupo quedan fuera.
2. Toda campaña activa del grupo necesita presupuesto y configuración conocidos para calcular el total. Si falta uno, se abstiene el grupo.
3. La evidencia económica deficiente vuelve inelegible solo a esa campaña. No se convierte en cero ni contamina a las demás.
4. La receptora debe cumplir la definición vigente de campaña topada y tener desempeño maduro suficiente con ACoS no mayor que su target. El volumen mínimo se calibrará con datos reales.
5. La donante inicial debe tener subutilización sostenida. No se elige solo por mal ACoS. Esa regla económica adicional necesita comparación en `shadow`.
6. Se elige un par por orden determinista. El movimiento es el menor entre porcentaje acotado, espacio hasta piso/techo y máximo absoluto por moneda.
7. El mismo entero de centavos se resta al donante y se suma a la receptora. No se redondean dos lados por separado.
8. Sin par, capacidad o evidencia nueva, el resultado es abstención.

El prototipo usa tres días topada para compactar escenarios. La implementación debe consumir `CampanaTopada`, cuya configuración actual es otra. Los porcentajes y montos del script no son valores aprobados.

## Aplicación y lotes parciales

Amazon no confirma varias campañas en una transacción. El orden externo es:

1. Persistir lote, decisiones e intenciones antes del primer HTTP.
2. Revalidar todas las bases.
3. Confirmar primero las reducciones de donantes.
4. Aplicar aumentos de receptoras solo después.

Sin intervención externa, un lote parcial puede dejar el total por debajo del original, no por encima. Una persona puede cambiar el total real; Orbit no lo corrige pisando su decisión.

Un intento ambiguo detiene el lote. La reconciliación lee Amazon. Si encuentra el destino, confirma sin otro PUT. Después reanuda solo lo pendiente cuya base siga vigente. Un rechazo determinista detiene el lote y deja cualquier efecto previo como compensación pendiente.

La reversa usa otro lote y otro actor. Reduce primero los aumentos confirmados y después restaura donantes. Una reversa parcial es válida. Solo toca campañas cuyo valor vigente siga siendo el destino confirmado de AUTO-05. Apagar no revierte.

## Modos

- `off`: no calcula lotes nuevos. Permite lectura, reconciliación y reversa explícita.
- `shadow`: calcula y registra planes y abstenciones. No libera aplicación, no consume evidencia y hace cero HTTP de escritura.
- `live`: crea una liberación nueva con evidencia y revisiones frescas. Solo esa liberación puede aplicarse.

El modo de presupuestos es independiente del modo de bids. La configuración usa el nivel más restrictivo entre plataforma y grupo. Ningún goal de bids activa presupuestos por arrastre.

## Pacing

El pacing exige gasto presente, moneda correcta, día del perfil correcto y observación fresca. Ausencia o dato viejo significa abstención.

La curva inicial puede ser lineal con holgura configurada. Si el gasto proyectado supera el presupuesto, el destino es `max(gasto_observado, piso)` sin superar la base de apertura. No aumenta una reducción anterior con la misma evidencia. Dayparting u otro dueño del campo bloquea `live`.

La fuente real, frecuencia, horario del perfil, restauración y comportamiento de Amazon tras un cambio intradía no están demostrados. Por eso esta entrega deja pacing en `shadow`.

## Matriz de fallos

| Frontera | Nivel | Comportamiento | Comprobación prototipo |
|---|---|---|---|
| Presupuesto o configuración ausente | Grupo | Abstención, total desconocido | `datos_limites` |
| Evidencia ausente, inmadura o stale | Campaña | Inelegible, nunca cero | `datos_limites` |
| Otra revisión antes del primer intento | Lote | Invalidado; replan fresco permitido | `invalidacion_antes` |
| Cambio manual tras reducir donante | Campaña/lote | Conserva lo humano, bloquea el grupo | `invalidacion_parcial` |
| Lote abierto con evidencia nueva | Grupo/moneda | No abre otro lote | `invalidacion_parcial` |
| Plan shadow usado en live | Decisión | Rechazo, cero intentos | `shadow_live` |
| Timeout, 429, 500, readback ambiguo | Intento | Sin reenvío ciego; GET y reanudación | `timeout` |
| Rechazo 4xx tras efecto previo | Lote | Alto; compensación explícita | `rechazo_reversa` |
| 401/403 | Perfil | Alto de AUTO-05, sin reintentos | `auth` |
| Reinicio/replay | Lote/intento | Deriva el siguiente paso del ledger y Amazon | `replay`, `timeout` |
| Gasto intradía ausente o stale | Campaña/día | Pacing se abstiene; redistribución no cambia | `pacing` |
| Autorización de total vencida | Autorización | Cero plan | `cambio_total` |

La base de datos se prueba en la implementación, no en esta simulación. Un error antes de persistir intenciones impide HTTP. Un error posterior deja estados recuperables. Un fallo de ingesta madura impide redistribuir; un fallo de gasto intradía solo detiene pacing.

## Módulos teóricos

- `app/optimizer/presupuesto.py`: tipos, elegibilidad, límites, transferencia única y pacing puro. Sin base ni red.
- `app/presupuesto_io.py`: lectura congelada, grupos, evidencia, lotes y estados derivados. No llama a Amazon.
- `app/apply_ajustes.py`: núcleo común de mutación manual y automática, orden posterior, readback y reversa.
- `app/cycle.py` y `app/cycle_apply.py`: integración con el ciclo y `apply_estados`, sin otra máquina de estados.

No se añade un optimizador matemático, un cliente Amazon, una cola ni un trabajador administrativo nuevo.

## Secuencia de implementación posterior

1. Medir grupos, cobertura, presupuestos, metas y escritores activos. Reproducir la política con observaciones históricas y comparar donantes. Ninguna escritura.
2. Implementar tipos, lectura y lotes en `shadow`. Verificar `app.cycle.atender_plataforma` con cero HTTP externo y estados persistidos.
3. Implementar el núcleo común de aplicación y reversa. Activar un grupo acotado tras probar el camino real con `app.cycle.atender_plataforma`, intención previa, orden posterior, 401/403, timeout, recuperación parcial y reversa.
4. Evaluar movimientos adicionales por evidencia solo si la limitación de un par deja demanda medida.
5. Integrar pacing en `shadow` cuando exista una fuente fresca y un único dueño del presupuesto. Su activación tiene otra aceptación.

Cada prueba de regresión deberá fallar contra el código anterior. Las pruebas deben observar decisiones, llamadas externas, montos confirmados y estados de recuperación, no helpers internos.

## Mediciones necesarias antes de fijar umbrales

- Campañas por grupo y plataforma, cuántas tienen presupuesto y configuración completos.
- Totales, pisos y techos actuales por grupo y moneda.
- Cobertura de métricas maduras, días topados y volumen por campaña.
- Distribución de utilización y ACoS relativo al target para donantes candidatos.
- Metas resueltas por la cascada y diferencias frente al target congelado del grupo.
- Órdenes manuales, lotes abiertos y cualquier dayparting activo.
- Disponibilidad, antigüedad y moneda del gasto intradía.

## Lo que el prototipo demuestra y lo que no

Demuestra conservación de centavos, separación de monedas, abstenciones, invalidación, bloqueo de lotes abiertos, rechazo de planes shadow, idempotencia, recuperación de timeout, reversa parcial/completa, freno de autenticación, cambio de total autorizado y pacing separado.

No demuestra rentabilidad, mejora de ventas, umbrales adecuados, concurrencia real, permisos PostgreSQL, disponibilidad de AMS ni comportamiento de Amazon. El archivo es desechable y no debe copiarse al producto.
