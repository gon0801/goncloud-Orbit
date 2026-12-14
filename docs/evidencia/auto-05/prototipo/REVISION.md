# Veredicto AUTO-05

## Recomendación

Usar el **candidato 2 como base**. Ningún candidato está listo para activar `live` tal como está.

El candidato 2 reúne las defensas más difíciles de añadir después. Reserva la evidencia antes del primer efecto live, detiene nuevas mutaciones tras 401/403, ejecuta una autorización explícita de cambio del total y compara de verdad contra repetición ingenua. Su fallo principal es más acotado que el de los otros dos. Permite una evidencia nueva mientras otro lote del grupo sigue incierto.

Injertar estos elementos antes de una implementación:

1. Del candidato 1, el bloqueo por lote parcial pendiente. Debe cubrir todo lote no terminal, no solo `parcial`, y actuar aunque llegue evidencia nueva.
2. En los tres, una liberación live separada del cálculo shadow. El ejecutor debe rechazar un plan que solo fue calculado en shadow. Volver a planificar en live debe crear esa liberación con evidencia y revisiones frescas.
3. Del candidato 1, la forma `Dinero(valor, moneda)` y la exposición clara de los estados parciales. El candidato 2 ya los distingue conceptualmente, pero su prototipo usa importes y moneda por separado.
4. Del candidato 3, la base presupuestaria de apertura del día para pacing. Evita que una reducción previa se convierta en la base de la siguiente.
5. Conservar del candidato 2 la reserva temprana de evidencia, el freno global por autenticación y la comparación ingenua ejecutada.

No activar pacing live con ninguno. La fuente real de gasto intradía sigue fuera de lo demostrado.

## Puntuación

| Criterio | Candidato 1 | Candidato 2 | Candidato 3 |
|---|---:|---:|---:|
| 1. Dinero y moneda | 5 | 5 | 4 |
| 2. Evidencia y pacing | 3 | 4 | 2 |
| 3. Propiedad y concurrencia | 4 | 3 | 4 |
| 4. Fallos e idempotencia | 3 | 4 | 2 |
| 5. Forma y simplicidad | 4 | 4 | 3 |
| 6. Prototipo y entrega | 4 | 5 | 2 |
| **Total sobre 30** | **23** | **25** | **17** |

La puntuación evalúa el diseño y el comportamiento del prototipo. No certifica concurrencia real, permisos PostgreSQL ni comportamiento de Amazon.

## Verificación ejecutada

Ejecuté `python3 prototype.py` en cada directorio. También comparé cada salida con `observed.txt` mediante `diff -u observed.txt <(python3 prototype.py)`. Las tres comparaciones terminaron sin diferencias.

Ejecuté la variante real del candidato 1 con `python3 prototype.py --policy naive --scenario mxn_usd`. Elevó MXN de 300.08 a 310.08 y USD de 40.00 a 44.00, ambos con `autorizacion_total=None`.

El candidato 2 ejecuta su variante ingenua dentro de `dos_dias_evidencia`. La segunda corrida mueve otros 7.11 MXN y termina con cuatro intentos. El candidato 3 solo calcula e imprime números para su variante ingenua en `prototype.py:744-751`. No invoca otra política ni el motor de aplicación.

Añadí variantes en memoria, sin editar los candidatos, para cruzar estados que los escenarios incluidos no ejercitan.

| Variante | Resultado observado |
|---|---|
| Plan shadow reutilizado después de cambiar la evidencia, candidato 1 | El plan viejo hizo dos efectos live. |
| La misma transición, candidato 2 | El plan viejo terminó `confirmado` con dos escrituras. |
| La misma transición, candidato 3 | El plan viejo terminó `aplicado` con dos escrituras. |
| Donante confirmado y receptora invalidada, candidato 1 | El lote quedó `invalidado`, sin evidencia consumida. Un replan con la misma evidencia redujo otra vez al donante de 190.03 a 180.03 y acumuló tres efectos. |
| Donante ambiguo, misma evidencia, candidato 1 | El estado `parcial` sí produjo `lote_parcial_pendiente`. |
| Donante ambiguo, misma evidencia, candidato 2 | El replan devolvió `evidencia_ya_reservada`. |
| Donante ambiguo, evidencia nueva, candidato 2 | Planeó y confirmó otro movimiento de 9.00 MXN. El lote viejo quedó después en `compensacion_pendiente`. |
| Donante ambiguo, misma evidencia, candidato 3 | Creó otro plan y redujo al donante de 175.01 a 150.01. La intención original siguió `pendiente`. |
| 401 en el donante, candidato 1 | Lo trató como efecto ambiguo. El retry reconcilió y continuó con la receptora hasta `confirmado`. |
| Autorización de total fechada 30 días antes, candidato 3 | La aceptó y aplicó dos escrituras. |

## Evaluación del candidato 1

### 1. Dinero y moneda: 5

`Dinero` combina `Decimal` y moneda en `prototype.py:24-30`. Las capacidades se cuantizan a centavos en `prototype.py:183-190`. La asignación resta y suma el mismo movimiento en `prototype.py:240-249`.

La ejecución MXN conservó 300.08, con 100.05 a 110.05 en la receptora y 200.03 a 190.03 en el donante. Los casos de techo y piso no produjeron movimiento. USD quedó aislado y sin donante. La variante ingenua demuestra que la conservación no es accidental.

### 2. Evidencia y pacing: 3

La madurez, frescura y presencia de datos se validan en `prototype.py:144-159`. Las ejecuciones con evidencia ausente, inmadura, stale e incompleta se abstuvieron. Pacing no consulta ACoS y distingue gasto ausente de gasto stale en `prototype.py:469-483`.

Hay una contradicción importante. El diseño consume evidencia después del primer efecto confirmado en `design.md:82-86`. El código la consume solo al confirmar todo el lote en `prototype.py:354-356`. La guarda de `prototype.py:208-209` cubre `parcial`, pero no `invalidado`.

La variante con donante ya confirmado y receptora invalidada produjo otro lote con la misma evidencia. Esto contradice la regla de no componer movimientos sin evidencia nueva.

### 3. Propiedad y concurrencia: 4

El diseño mantiene un solo escritor por `apply_ajustes`, con privilegio administrativo y sin permisos para `app_decide`, en `design.md:90-96` y `design.md:150-153`. Las bases y revisiones se comprueban antes de escribir en `prototype.py:318-339`.

El orden es correcto. `prototype.py:313` ordena primero las reducciones. La salida confirma al donante antes que a la receptora. La reversa invierte el orden en `prototype.py:360-375`, primero reduce a la receptora y luego restaura al donante.

La simulación no prueba candados reales ni una orden posterior concurrente. La invalidación después del primer efecto además pierde la protección de evidencia descrita arriba.

### 4. Fallos e idempotencia: 3

El replay completo no añade efectos. El timeout se reconcilia sin otro PUT y el 403 incluido no reenvía. Los estados pendientes impiden continuar ciegamente en `prototype.py:327-350`.

Solo 403 tiene rama de autenticación, en `prototype.py:341-343`. La variante 401 siguió la rama genérica de `prototype.py:348-350` y después continuó hasta confirmar. Esto contradice `design.md:129-131`, que exige el mismo alto para 401 y 403.

El cambio shadow a live tampoco está forzado. `prototype.py:307-309` evita efectos en shadow, pero no registra que el plan sea no ejecutable. Mi variante aplicó ese mismo plan después de cambiar la evidencia.

### 5. Forma y simplicidad: 4

Los tipos hacen visibles dinero, evidencia, campaña, cambio y lote. La política de redistribución queda separada de `aplicar`. El diseño de módulos es claro y no añade otro escritor.

El prototipo reparte el estado entre varios conjuntos y diccionarios en `prototype.py:84-93`. Admite combinaciones como lote invalidado con efectos previos y evidencia sin consumir, sin representar ese caso como un estado propio. Pacing devuelve texto en vez de un lote ejecutable, así que su integración queda menos comprobada.

### 6. Prototipo y entrega: 4

Los nueve escenarios son ejecutables, la salida coincide con `observed.txt` y la variante ingenua usa el mismo planificador y aplicador. La recomendación por etapas empieza en shadow y deja pacing para después.

Faltan los casos que rompen sus invariantes. No incluye invalidación después del primer efecto, 401 ni rechazo de un plan shadow viejo. Tampoco ejecuta un cambio de total explícitamente autorizado.

## Evaluación del candidato 2

### 1. Dinero y moneda: 5

La asignación calcula capacidades y movimientos en centavos en `prototype.py:249-300`. La ejecución transfirió exactamente 6.67 MXN y conservó 111.10. MXN y USD conservaron sus totales por separado.

`AutorizacionTotal` incluye actor, grupo, moneda, total observado, destinos y revisiones en `prototype.py:121-131`. El cambio autorizado de 200.00 a 205.00 MXN se ejecutó, y la ausencia de autorización impidió el plan. Los límites por campaña, cambio y movimiento agregado son importes, no cuotas de operaciones.

### 2. Evidencia y pacing: 4

Toda la foto debe ser madura, fresca y compartir evidencia en `prototype.py:193-221`. Los datos ausentes detienen el grupo. La reserva se realiza al iniciar la aplicación live, antes de validar y escribir, en `prototype.py:454-459`.

La variante parcial confirmó la ventaja de esta decisión. Con la misma evidencia, el replan devolvió `evidencia_ya_reservada` aunque el lote estaba incierto.

Pacing recibe gasto y tiempo, no ventas, en `prototype.py:347-376`. La ejecución redujo 100.00 a 90.00 MXN y los datos ausentes o stale no produjeron plan.

Falta la otra mitad de la guarda. `planificar` en `prototype.py:399-406` no revisa si existe un lote abierto. Mi variante con evidencia nueva movió otros 9.00 MXN antes de reconciliar el anterior.

### 3. Propiedad y concurrencia: 3

El diseño reutiliza el aplicador común y mantiene la escritura en el actor equivalente a `app_admin`, en `design.md:62-70`. La propiedad exclusiva del campo bloquea dayparting. Las revisiones se revalidan antes del lote y antes de cada efecto en `prototype.py:429-442` y `prototype.py:467-473`.

Las reducciones van primero mediante `prototype.py:467`. La variante mostró donante a 90.00, luego donante a 81.00 y después receptora a 109.00. Cada lote respetó el orden, pero el segundo no debió abrirse.

La reversa reduce primero los aumentos porque reutiliza ese orden con deltas invertidos en `prototype.py:518-545`. La ejecución restauró ambos presupuestos con dos efectos adicionales.

La nota baja a 3 porque el prototipo contradice `design.md:81`. Un lote abierto no bloquea otros lotes del grupo cuando cambia la evidencia.

### 4. Fallos e idempotencia: 4

Timeout, 429, 500 y readback ambiguo comparten la rama de efecto posible en `prototype.py:419-427`. El replay devuelve el resultado persistido sin escribir. La reconciliación confirma por lectura en `prototype.py:496-516`.

Tanto 401 como 403 activan `bloqueado_auth` en `prototype.py:479-486`. La ejecución 401 mantuvo dos intentos antes y después del replay. Es el mejor tratamiento de autenticación de los tres.

La recuperación es conservadora cuando una lectura no confirma todo. Deja `compensacion_pendiente` y no reenvía. Sin embargo, aceptar otro lote con evidencia nueva rompe el aislamiento de esa recuperación. El plan shadow viejo también se ejecutó en live en mi variante.

### 5. Forma y simplicidad: 4

El diseño separa redistribución, total y pacing. Los estados `incierto`, `compensacion_pendiente` y `detenido_auth` hacen explícitos casos que el candidato 1 mezcla. La autorización de total tiene una forma concreta y comprobable.

El prototipo usa `Decimal` suelto y coloca la moneda en la campaña o el lote, no en cada importe. `Motor` concentra planes, resultados, confirmaciones, reversas, intentos, fallos y bloqueo de autenticación en `prototype.py:383-397`. Es comprensible, pero exige seguir más estado mutable que el candidato 1.

### 6. Prototipo y entrega: 5

Ejecuta doce escenarios, incluidos total explícito, autenticación, reversa y reconciliación. La salida coincide con `observed.txt`.

La comparación ingenua es real. `prototype.py:671-688` usa el mismo planificador y motor con `exige_nueva=False`. La segunda corrida produce nuevos destinos y dos intentos adicionales. Los modos permiten empezar en shadow sin reservar evidencia.

Los escenarios incluidos no cubren un lote incierto seguido de evidencia nueva ni el rechazo de un plan shadow viejo. Esos casos deben añadirse antes de usar el prototipo como aceptación.

## Evaluación del candidato 3

### 1. Dinero y moneda: 4

Las ejecuciones conservaron 300.02 MXN y 30.02 USD. La redistribución usa el mismo monto en ambas puntas en `prototype.py:227-259`. El reparto del total asigna residuos por mayor fracción en `prototype.py:381-400`, y el cambio autorizado llegó exactamente a 330.00 MXN.

La redistribución no llama a `_validate_targets`, así que no aplica allí el límite de total del grupo definido en `prototype.py:429-430`. Tampoco hay una comprobación separada de `TECHOS_HUMANOS_POR_MONEDA`.

La autorización aceptada con fecha de 30 días antes contradice la caducidad exigida por `design.md:63-67`. `Authorization` ni siquiera contiene vencimiento en `prototype.py:93-105`, y `propose_total` no valida que el día sea vigente en `prototype.py:271-301`.

### 2. Evidencia y pacing: 2

Las abstenciones por datos ausentes, stale e inmaduros funcionan. La clave incluye contenido maduro y no el día del reloj. Pacing separa gasto de evidencia madura y calcula desde la apertura en `prototype.py:340-350`.

El consumo llega demasiado tarde. La propuesta consulta `evidence_applied` en `prototype.py:207-209`, pero ese conjunto solo se actualiza en `_seal`, después de confirmar todo, en `prototype.py:482` y `prototype.py:515-520`.

La variante con donante ambiguo creó otro plan con la misma clave. Redujo al donante dos veces y dejó la intención original pendiente. Es una violación directa de la regla principal de pacing de decisiones maduras.

### 3. Propiedad y concurrencia: 4

El diseño conserva `app_decide` en lectura y el escritor administrativo en `apply_ajustes`, en `design.md:83-90`. Las revisiones y los importes se validan antes del primer efecto y antes de cada campaña en `prototype.py:445-470`.

`prototype.py:452-458` ordena donantes antes que receptoras. La variante escribió donante a 175.01, donante a 150.01 y receptora a 125.01. El orden dentro de cada lote es correcto, aunque el segundo lote no debió existir.

No hay un bloqueo efectivo de replanificación mientras una intención anterior sigue pendiente. El prototipo tampoco implementa la reversa descrita en `design.md:126-130`.

### 4. Fallos e idempotencia: 2

El mismo plan aplicado dos veces no duplica efectos. Una escritura ambigua bloquea su retry y la reconciliación no reenvía en `prototype.py:433-504`.

No existe manejo ejecutable de 401/403 ni un alto de perfil. Solo hay `AmbiguousWrite`. Tampoco hay reversa ejecutable. La afirmación de que un reinicio converge queda apoyada en memoria, no en recuperación durable.

El escenario incluido reutiliza directamente un plan shadow al pasar a live en `prototype.py:643-650`. Esto contradice `design.md:98`, que exige replanificar. Mi variante con evidencia posterior también aplicó el plan viejo.

### 5. Forma y simplicidad: 3

`Plan` reúne tipo, grupo, moneda, evidencia, bases y destinos. La apertura diaria es una buena pieza para pacing. El reparto de centavos residuales está aislado en una función.

Los importes no llevan moneda en su tipo y `Campaign` es mutable. `Engine` combina decisiones, aplicación, límites diarios, intenciones y consumo de evidencia. Los estados son cadenas sueltas y el sellado tardío permite un estado parcial que la planificación no reconoce.

### 6. Prototipo y entrega: 2

Los nueve escenarios incluidos terminan y su salida coincide con `observed.txt`. Cubren los ejemplos básicos de moneda, límites, invalidación, pacing y repetición.

La comparación ingenua no es una variante del sistema. `prototype.py:744-751` parte de números ya calculados, hace otra multiplicación y la imprime. No prueba que un segundo plan sería válido ni cómo interactuaría con intenciones pendientes.

El escenario de modos demuestra lo contrario del diseño al aplicar el mismo plan shadow en live. Faltan autenticación, reversa, readback divergente y consumo de evidencia tras parciales.

## Contradicciones decisivas

### Consumo de evidencia tras lotes parciales

- **Candidato 1.** Bloquea `parcial`, pero pierde la protección cuando el lote pasa a `invalidado` después de un efecto. La evidencia se consume solo al final.
- **Candidato 2.** Consume o reserva la evidencia al inicio live y bloquea correctamente la misma evidencia. Debe además bloquear cualquier evidencia nueva mientras exista un lote no terminal.
- **Candidato 3.** No consume evidencia hasta el cierre completo. Permite componer otro lote con la misma evidencia y una intención vieja pendiente.

La regla recomendada es reservar evidencia al persistir el primer lote live y mantener un bloqueo de grupo hasta confirmación, reversa o compensación terminal. Una invalidación sin efectos puede ser terminal. Una invalidación con efectos debe quedar abierta.

### Cambio shadow a live

Los tres diseños dicen que live replanifica con datos frescos. Los tres prototipos aceptan el objeto viejo si se pasa directamente al aplicador. El candidato 3 incluso lo hace en su escenario incluido.

El identificador de contenido no basta para corregirlo. Un plan shadow y uno live idénticos pueden tener el mismo hash. Hace falta un registro de liberación live creado después del cambio de modo. El aplicador debe rechazar planes ausentes de ese registro.

### Comparación ingenua

- El candidato 1 ejecuta un top-up real sin conservación ni autorización del total.
- El candidato 2 ejecuta repetición real con la misma evidencia y demuestra composición.
- El candidato 3 imprime aritmética independiente. Su salida no es evidencia de comportamiento del motor.

Para la aceptación futura conviene conservar las dos comparaciones reales de los candidatos 1 y 2.

### Orden donante y receptora

Los tres ordenan reducciones antes que aumentos. Un fallo parcial puede dejar menos total, no más. Las reversas ejecutables de los candidatos 1 y 2 reducen primero a las receptoras.

Este orden no compensa la ausencia de bloqueo entre lotes. Las variantes de los candidatos 2 y 3 muestran escrituras donante-primero que aun así componen decisiones indebidas.

### Recuperación y permisos del escritor

Los tres diseños reutilizan `apply_ajustes`, mantienen la escritura en `app_admin` y no otorgan permisos a `app_decide`. Es la decisión correcta y común. Los prototipos no prueban esos permisos reales.

El candidato 2 tiene la mejor base de recuperación por sus estados de incertidumbre, compensación y autenticación. El candidato 1 necesita equiparar 401 con 403. El candidato 3 necesita implementar autenticación, reversa y consumo temprano antes de comparar recuperación.

## Forma común y supuestos no resueltos

Los tres comparten la misma forma general. Usan lotes por grupo y moneda, destinos absolutos, donantes antes que receptoras, un escritor existente, modos off/shadow/live y pacing separado. La recomendación no necesita un optimizador nuevo.

Hay tres diferencias de dominio que el encargo no fija:

1. El candidato 1 vuelve inelegible solo a la campaña con evidencia deficiente. Los candidatos 2 y 3 detienen todo el grupo. Debe decidirse si una foto común exige métricas completas incluso de campañas que no participan.
2. El candidato 1 busca donantes con desempeño peor que el objetivo. El candidato 2 usa baja utilización. El candidato 3 usa ROAS bajo. La regla económica de donante debe compararse en shadow antes de live.
3. Pacing es por campaña en los candidatos 1 y 2, y por grupo en el candidato 3. Debe fijarse la unidad de autorización y restauración antes de integrar una fuente de gasto.

No promedié estas diferencias. La base recomendada adopta la foto completa del candidato 2 por conservadurismo, pero la regla económica de donante sigue necesitando evidencia de negocio.

## Secuencia recomendada

1. Corregir primero reserva de evidencia, bloqueo de lotes abiertos y liberación shadow/live. Añadir las variantes de este veredicto como escenarios ejecutables.
2. Ejecutar solo redistribución en shadow. Comparar donantes y umbrales sin escribir.
3. Activar live para un grupo acotado solo después de probar intención previa, readback, orden posterior, 401/403, recuperación parcial y reversa en el aplicador real.
4. Mantener cambio del total como operación separada con autorización vigente.
5. Dejar pacing en shadow hasta comprobar gasto fresco, base de apertura, restauración autorizada y ausencia de dayparting.

## Principios aplicados

- **Prove It Works.** Ejecuté los artefactos y construí variantes para los estados parciales y transiciones que las descripciones no comprobaban. La recomendación se apoya en efectos observados.
- **Minimize Reader Load.** Elegí la base que conserva un solo escritor y exige añadir menos estados de recuperación. Los injertos reutilizan piezas ya propuestas en vez de crear otro motor.
