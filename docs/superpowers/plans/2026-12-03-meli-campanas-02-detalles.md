# Plan de implementación: MeLi Campañas 02 (los 13 detalles de la auditoría de MeLi Campañas 01)

- **Pedido de David (2026-12-03):** «sí, corrige los 13 detalles en un PR».
- **Origen:** la auditoría del conjunto de MELI CAMPANAS 01 (Opus, sesión `goncloud-orbit-73`) dejó 13 P2. Están transcritos uno por uno en `docs/evidencia/meli-campanas-01/despliegue/despliegue-2026-12-03.md`, sección 0.1. Este plan los numera igual.
- **Diseño que manda:** `docs/superpowers/specs/2026-12-02-meli-campanas-01-design.md`. Este plan no cambia el diseño; corrige el código donde se aparta de él y cierra las esquinas.
- **Veredicto independiente previo al código:** **Gemini 4 Neon: APROBADO** en la ronda 2, sin P0/P1 (sección «Revisión» al final).
- **Base verificada:** `origin/master` `a0b02e6b`. Producción corre `29925be6` con `0107` aplicada, mapa en `config_version` 79 (alto `356150418` ROAS 4.5, medio `356150422` ROAS 6.0) y modo `live`. Abiertas hoy: ids 8 (`subir_presupuesto`), 9 (`pausar_fuga_30d`), 15 (`mover_campana`), 16 a 20 (`incluir_publicacion` con `campaign_id` y sin `grupo` en `valores_sugeridos`) y 21 (`iniciar_prueba`, también sin `grupo`).
- **Alcance innegociable:** Orbit **solo propone**. Nada escribe en Mercado Libre ni manda avisos. Sin migración nueva.
- **Entrega:** un PR de código (este plan va en su propio PR, sin código), un despliegue y la comprobación de un ciclo.

## Reglas de AGENTS.md que este plan fija por escrito

- **Regla 3 (faltante = `None`).** Un dato que no se pudo leer nunca cierra una propuesta ni cuenta como condición incumplida: el motivo va a `MOTIVOS_INDETERMINADOS`.
- **Regla 4.** Montos en `Decimal`; nada de `float`.
- **Regla 8.** Antes de fijar una invariante, el implementador corre en producción como `orbit_read` el `SELECT` que la confirma y lo pega en el PR. Mínimo: (a) `valores_sugeridos` de las abiertas 15 a 21; (b) días con `cost` no nulo por campaña activa en los últimos 7 días cerrados; (c) `status` de las campañas en `v_meli_ads_campana_estado_actual`.
- **Regla 9.** Cada prueba nueva falla primero contra `master` `a0b02e6b`. Esa salida va en el PR, junto con la salida pasando.
- **Topes de tamaño (`tests/test_architecture.py`).**
  - `app/meli_ads/campanas.py` mide 900, el tope de módulo. La lógica de pruebas (`gasto_referencia`, `presupuesto_sin_gastar`, `cupo_pruebas`, `contribucion_prueba`, `propuesta_prueba`, inicios, `_vendio`, `items_en_prueba`, `evalua_terminar`, `propuesta_terminar`, `_selecciona_pruebas`) se muda a un módulo nuevo `app/meli_ads/pruebas.py`, que entra al candado `test_meli_ads_campanas_son_puras`. Ningún módulo de `app/meli_ads/` pasa de 900.
  - `politica.py` tiene techo exacto 1024. Al mudar `MOTIVOS_INDETERMINADOS` a `campanas.py` baja. El techo se fija al tamaño final exacto con el comentario «MELI CAMPANAS 02: … exacto».
- **Una fuente por dato.** Cada cosa tiene un solo dueño (detalle 9). Ningún arreglo agrega una segunda copia.

## Los 13 arreglos

Cada fila dice qué cambia y qué prueba lo demuestra. Las pruebas puras van en `tests/test_meli_ads_campanas.py`. Las de punta a punta llaman a `ejecutar_ciclo_meli_ads` (`app/meli_ads/ciclo.py`) con la base de pruebas, igual que las `test_ciclo_*` que ya existen en ese archivo.

1. **El historial de pruebas filtra por modo.** `_SQL_HISTORIAL_PRUEBAS` (`ciclo.py`) agrega `AND modo = %s` y `_lee_historial_pruebas` recibe el modo vigente. Así, una prueba solo cuenta en el modo donde ocurrió (diseño, sección 6).
   - *Prueba (punta a punta):* con un `iniciar_prueba` `aplicada_observada` en `shadow` y el modo en `live`, la publicación sin ventas sí recibe `iniciar_prueba` en `live`. En `master`, el motivo es `prueba_ya_hecha`.
2. **`terminar_prueba` cuenta para la espera de 90 días.** `_vencida` (`campanas.py`) también cuenta un cierre de `terminar_prueba`, pero solo en estado `aplicada_observada`: un descarte no fue una pausa. Los tipos de antes (`pausar_fuga_30d` y `ajustar_acos_margen`) siguen igual.
   - *Prueba (pura):* `terminar_prueba` aplicada hace 20 días, y después una venta en el ledger. `incluir_publicacion` da `anti_ping_pong`. Si el cierre fue un descarte, sí se propone.
3. **Una inclusión vieja que ya corre queda como aplicada.** En `_cierre_inclusion` (`campanas_cierre.py`), la revisión de `ad_status == "active"` va antes de la de `pedida is None`. Si el anuncio ya corre, se cierra como `aplicada_observada` con `anuncio_activado` y conserva su medición de 14 días. Solo si no corre caduca con `destino_cambio`.
   - *Prueba (pura):* una `incluir_publicacion` sin `campaign_id`, con el anuncio `active` y el mapa presente, cierra `aplicada_observada`. En `master` cierra `obsoleta`.
4. **El cupo de pruebas mide bien el presupuesto libre.**
   - `presupuesto_sin_gastar` calcula por campaña activa: `budget − gasto de los días observados / número de días observados`, dentro de los 7 días cerrados. Una campaña sin ningún día observado aporta 0, como si gastara todo su presupuesto. Ya no se divide entre 7 cuando falta un día. Sin campañas activas, o con un `budget` nulo, sigue valiendo `None`.
   - `cupo_pruebas` también descuenta las pruebas en curso que empezaron hace menos de 7 días: publicaciones de `items_en_prueba` cuyo inicio cumple `fecha_corte − inicio < 7`. Su gasto todavía no se refleja completo en el promedio. Queda `cupos = max(0, min(3, por_presupuesto) − abiertas − recientes)`.
   - *Pruebas (puras):* (a) una campaña con 6 días de 7 promedia entre 6; (b) una campaña sin días aporta 0; (c) una prueba que empezó hace 3 días baja el cupo en 1 y una que empezó hace 8 no.
5. **La señal de estructura del diseño (sección 6, punto 5).** En `_con_mapa`, si `activos_en_campana(entrada, mapa.alto) > TOPE_ANUNCIOS_CAMPANA` (30), se anota `motivos["senal_estructura:<campaign_id alto>"] = "grupo_alto_mas_de_30"`. No se abre propuesta ni aviso. El implementador comprueba que `/cortes` y `evaluacion_como_json` aceptan esa clave sin romperse.
   - *Prueba (pura):* con 31 anuncios activos en la campaña alta aparece el motivo; con 30 no.
6. **Una sola regla para «publicación protegida por estar en prueba».** Una función nueva en `pruebas.py`, `protegidas_por_prueba(entrada) -> frozenset[str] | None`:
   - Devuelve `None` si el historial no se pudo leer (detalle 7).
   - Devuelve `frozenset()` solo si el mapa no está configurado (`entrada.mapa is None and entrada.mapa_disponible`). Sin mapa no existe `terminar_prueba`, así que la fuga vuelve a ser la salida.
   - En los demás casos devuelve `items_en_prueba(entrada)`, también con el mapa ilegible (`not entrada.mapa_disponible`). `items_en_prueba` no usa el mapa, y una prueba en curso sigue protegida aunque el mapa falle.
   - La usan las dos rutas de la fuga en `politica.py`: la apertura (hoy en la línea 937) y la reevaluación de cierre en `_condicion_sigue` (hoy en la línea 745). Así no queda una ruta que abre y otra que cierra la misma propuesta en cada ciclo.
   - *Pruebas (puras):*
     - (a) Mapa ilegible y una publicación en prueba con números de fuga: no se abre `pausar_fuga_30d` y el motivo es `en_prueba`.
     - (b) Mapa ilegible y una `pausar_fuga_30d` ya abierta sobre esa publicación: dos ciclos seguidos sobre la misma entrada no la cierran y la reabren en bucle. Contra `master`, el primer ciclo abre la fuga y el segundo la cierra y la vuelve a abrir.
     - (c) Mapa no configurado: la fuga aplica normal.
7. **Si falla la lectura del historial, el resto del ciclo sigue.**
   - En `_lee_entrada` (`ciclo.py`), `_lee_historial_pruebas` y `_lee_dias_prueba` van dentro de un savepoint. La forma es `try:` por fuera y `with conn.transaction():` anidado por dentro, para que el `ROLLBACK TO SAVEPOINT` ocurra antes del `except psycopg.Error:`. Ante el error quedan `historial_pruebas=()`, `dias_prueba={}` y `historial_disponible=False`, y la misma `conn` sigue usable para las lecturas siguientes.
   - `Entrada` (`politica.py`) gana el campo `historial_disponible: bool = True`. Con `False`:
     - `iniciar_prueba` y `terminar_prueba` dan `historial_no_disponible`.
     - Las abiertas de esos dos tipos se conservan: `observa_cierre` devuelve `None`.
     - La fuga no abre propuestas nuevas, con motivo `historial_no_disponible` (`_pausar_fuga` recibe `None` de `protegidas_por_prueba`), y su reevaluación de cierre da `None`.
     - La inclusión, el movimiento, `subir_presupuesto` y `ajustar_acos_margen` corren normal.
   - *Prueba (punta a punta):* `ejecutar_ciclo_meli_ads` con un error SQL **real** en Postgres. El `monkeypatch` reemplaza `ciclo._SQL_HISTORIAL_PRUEBAS` por una consulta a una tabla que no existe; no se lanza la excepción desde Python. Así, la transacción de verdad queda abortada, y solo un savepoint bien puesto permite seguir. El ciclo termina, guarda su evaluación, abre la `subir_presupuesto` esperada y no toca la `iniciar_prueba` abierta. Contra `master`, el ciclo entero se cae. Mismo precedente que `tests/test_meli_ads_ui_campanas.py`, que provoca el error SQL sobre `conn`.
8. **Cada propuesta guarda su grupo y se cierra si su destino cambia.**
   - `incluir_publicacion` y `propuesta_prueba` agregan `"grupo": destino.grupo` a `valores_sugeridos`, igual que `mover_campana`.
   - En `campanas_cierre.py`, el cierre de `incluir_publicacion`, `iniciar_prueba` y `mover_campana` calcula `destino_de(entrada, mapa, anuncio)` con la foto de hoy, después de las revisiones de «ya corre» y de `_destino_cambio`:
     - Si el motivo del destino es indeterminado, se conserva.
     - Si la acción de hoy sigue siendo la misma, pero con otra `campaign_id` distinta de la pedida, se cierra `obsoleta` con `destino_cambio` y el mismo ciclo la reabre con el destino correcto.
     - Si la acción de hoy ya no es esa (por ejemplo, `se_queda` para un `mover_campana`), se cierra `obsoleta` con `condicion_ya_no_se_cumple`.
   - Las abiertas de producción sin `grupo` (16 a 21) siguen su camino: su `campaign_id` coincide con el destino de hoy y se conservan. No hay reaperturas en masa al desplegar.
   - *Pruebas (puras):* (a) con un `mover_campana` abierto hacia alto, el margen baja de 40 a 35: cierra con `condicion_ya_no_se_cumple` si el anuncio ya está en medio, o con `destino_cambio` si está en una tercera campaña; (b) en una inclusión abierta hacia alto, el margen cae a 30: se cierra y se reabre hacia medio en el mismo ciclo; (c) las abiertas sin `grupo` y con su destino vigente se conservan.
9. **Una sola fuente para el inicio de la prueba y para los motivos indeterminados.**
   - `pruebas.inicios_prueba(historial)` es el único cálculo del inicio. `ciclo.py` borra `_inicios_prueba` y la llama, y las funciones que hoy usan `fechas_inicio_prueba(entrada)` pasan `entrada.historial_pruebas`.
   - `MOTIVOS_INDETERMINADOS` vive solo en `campanas.py`, con el conjunto actual de `politica.py`, que ya contiene a la de `campanas_cierre.py`. `politica.py` y `campanas_cierre.py` lo importan de ahí.
   - *Prueba:* las pruebas existentes siguen verdes. Una prueba de arquitectura comprueba que `MOTIVOS_INDETERMINADOS = ` aparece una sola vez en `app/meli_ads/`.
10. **El texto de «mover y activar» dice que primero hay que moverla.**
    - `incluir_publicacion` guarda `contexto["campana_actual"]` con el nombre real de la campaña, y `accion_humana = "Muévela a la campaña X y actívala en Mercado Libre Ads"`, **solo si se cumplen las cuatro condiciones**:
      - `anuncio.ad_status != "idle"`.
      - `anuncio.campaign_id` no es nulo y es distinto del destino.
      - `_campana_de(entrada, anuncio.campaign_id)` existe.
      - Esa campaña tiene `nombre` no vacío.
    - Si falta cualquiera, no se guarda `campana_actual` y queda la frase de hoy. En producción, los 21 anuncios `idle` traen `campaign_id = '301621274'`, que no está en `v_meli_ads_campana_estado_actual` (`docs/evidencia/meli-campanas-01/asignacion.out.txt`). Nunca se muestra un número de campaña.
    - En `lectura.py`, si existe `campana_actual`, la frase es «Pásala de {actual} a {campaña} y actívala». Si no existe (sin campaña, o una abierta vieja), queda la frase de hoy.
    - Textos sin jerga.
    - Se actualiza la ficha `.cursor/skills/verify-orbit/features/` de `/cortes` y se comprueba con `orbit-verify`.
    - *Pruebas:*
      - (a) Puras: un anuncio `paused` en una campaña con nombre guarda `campana_actual`. Un anuncio `idle` con `campaign_id = "301621274"`, ausente de `entrada.campanas`, no la guarda y su `accion_humana` no contiene dígitos de campaña.
      - (b) En `tests/test_meli_ads_ui_campanas.py`, las dos frases según haya o no `campana_actual`.
11. **Prueba de punta a punta del paso exacto del despliegue.** Usa `ejecutar_ciclo_meli_ads` con la base de pruebas:
    - Datos de entrada: 5 `incluir_publicacion` abiertas sin `campaign_id` (una con el anuncio ya `active`), el mapa guardado con `guarda_config` y la campaña media `paused`.
    - Primer ciclo: la del anuncio activo cierra `aplicada_observada` (detalle 3); las demás cierran `obsoleta` con `destino_cambio`; se reabren solo las de destino alto, con `campaign_id` y `grupo`; las de medio quedan con `campana_destino_no_activa`.
    - Segundo ciclo con los mismos datos: 0 propuestas y 0 cierres.
12. **Una campaña con estado desconocido hace esperar.** En `destino_de` (`campanas.py`), si un anuncio `active` está en una campaña que aparece en la foto con `status` nulo, el resultado es `Destino(..., "dato_faltante", "esperar")`. `dato_faltante` es indeterminado, así que no se mueve ni se cierra nada.
    - *Prueba (pura):* con `status=None` no hay `mover_campana`, y una `mover_campana` abierta se conserva.
13. **La expectativa de la reversa de `0107`.** Corregir el plan `docs/superpowers/plans/2026-12-03-meli-campanas-01.md`, bloque D, punto 5:
    - Antes del primer ciclo que cree un tipo nuevo, la reversión es `rollback.sh` más la reversa de `0107`.
    - Después, la reversa se niega a correr. Es lo esperado: la marcha atrás es solo de código con `rollback.sh` y el `CHECK` ampliado se queda. El código anterior es compatible con ese `CHECK` (no crea esos tipos) y deja abiertas, sin tocarlas, las propuestas de tipos que no conoce.
    - Agregar la misma nota al documento de evidencia del despliegue, sección de reversión.
    - Solo documentación.

## Matriz de fallos

| Frontera | Nivel y por qué | Timeout, 429/500, 401/403, vacío | Pieza de la que depende, apagada o ilegible | Cambio de modo, cierre del día, reinicio a la mitad | Prueba |
|---|---|---|---|---|---|
| Lectura del historial y de los días de prueba (Postgres) | Por publicación: la prueba es de una publicación | No aplica (lectura local). Un error de base en esa lectura deja `historial_disponible=False` con savepoint; el resto del ciclo corre | Las reglas de prueba y la fuga se abstienen con `historial_no_disponible`; no se cierra nada de esos tipos | El historial filtra por modo (detalle 1). El ciclo es una sola TX: si se cae a la mitad, no queda nada a medias | Detalles 1 y 7 (punta a punta) |
| Mapa de campañas (`config_version`) | Por grupo | No aplica | Mapa ilegible: las pruebas siguen protegidas de la fuga y la misma regla vale para abrir y para cerrar (detalle 6). Sin mapa configurado: la fuga aplica, igual que hoy | Un mapa nuevo vale desde el ciclo siguiente; las abiertas con otro destino se reabren una vez (detalle 8) | Detalles 6 y 8 |
| Foto de campañas y anuncios (ingesta MeLi ya guardada) | Por campaña y por anuncio | La ingesta ya maneja la red. Si la foto no cubre el día, el ciclo se abstiene como hoy (`ingesta_desactualizada`) | Campaña con `status` nulo: espera (detalle 12). Día de gasto faltante: promedio sobre los días observados; campaña sin días aporta 0 (detalle 4) | El cupo se recalcula en cada ciclo; repetir el ciclo el mismo día no abre nada nuevo | Detalles 4, 11 y 12 |
| Margen cruza el corte con propuesta abierta | Por publicación | No aplica | Margen no disponible: motivo indeterminado, se conserva | El ciclo siguiente cierra y reabre una sola vez con el destino nuevo | Detalle 8 |
| Pantalla `/cortes` | Por propuesta | Sin cambios en su manejo de errores (savepoint propio de MELI CAMPANAS 01) | Una abierta vieja sin `campana_actual` muestra la frase de antes. Un anuncio `idle` con campaña fantasma nunca muestra el número | No aplica | Detalle 10 |

## Bloques (en serie; cada uno termina en una comprobación)

### Bloque A: código y pruebas (un solo PR)

1. Mudar la lógica de pruebas a `app/meli_ads/pruebas.py` sin cambiar comportamiento. Agregarla al candado de pureza. La suite de MELI queda verde antes de seguir.
2. Detalles 9 y 13, que no cambian comportamiento.
3. Detalles 1 a 8, 10 y 12, cada uno con su prueba fallando primero contra `master`.
4. Detalle 11.
5. Techo de `politica.py` al tamaño exacto final y `graphify update .`.

**Acepta:**
- `pytest tests/test_meli_ads_campanas.py tests/test_meli_ads_politica.py tests/test_meli_ads_ciclo.py tests/test_meli_ads_ui_campanas.py tests/test_meli_ads_ui.py tests/test_architecture.py` en verde.
- La suite completa sin regresiones nuevas contra `master`. Las pruebas corren en Linux, nunca en la Mac.
- La salida de las pruebas fallando contra `a0b02e6b` y pasando después, pegada en el PR.
- El revisor asignado (Opus) aprueba sin P0/P1, con la política de rondas de `CLAUDE.md`.

### Bloque B: despliegue y comprobación

1. Auditoría del diff completo por un modelo distinto al implementador. Con un solo PR, la revisión de Opus del bloque A vale como auditoría si cubre todo el diff contra `a0b02e6b`.
2. `tools/despliegue/desplegar.sh` y después `tools/despliegue/checklist.sh`. Sin migración.
3. Correr un ciclo con `ejecutar_ciclo_meli_ads`, como en MELI CAMPANAS 01. Comprobar como `orbit_read`:
   - La corrida termina `ok`.
   - Las abiertas 15 a 21 siguen abiertas, o cambian solo si su destino cambió de verdad. Cada cambio se explica en la evidencia.
   - Las propuestas nuevas de inclusión y prueba traen `grupo`.
   - No aparece ninguna `pausar_fuga_30d` sobre una publicación en prueba.
   - Un segundo ciclo no abre ni cierra nada.
   - `/cortes` responde 200 con los textos nuevos.
4. Evidencia en `docs/evidencia/meli-campanas-02/despliegue.md`, en un PR de documentación.
5. Si una comprobación falla: `tools/despliegue/rollback.sh`. No hay migración que revertir.

**Acepta:** checklist verde, ciclo `ok`, segundo ciclo sin cambios y la evidencia integrada.

## Revisión

Revisor independiente del plan, antes del código: **Gemini 4 Neon** (`agy`, modo plan, solo lectura), contra el código real de `a0b02e6b`.

- **Ronda 1: CAMBIOS (3 P1), todos corregidos en este plan.**
  1. Detalle 10: los anuncios `idle` traen `campaign_id = '301621274'`, que no existe como campaña, y `/cortes` habría mostrado ese número. Ahora se exigen las cuatro condiciones. Confirmado en producción como `orbit_read`: 21 `idle` y 3 `hold` con ese `campaign_id`.
  2. Detalle 6: con el mapa ilegible, `protegidas_por_prueba` devolvía `frozenset()` y la fuga podía caer sobre publicaciones en prueba. Ahora devuelve `items_en_prueba` también con el mapa ilegible.
  3. Detalle 7: la prueba del savepoint lanzaba la excepción desde Python sin abortar la transacción en Postgres. Ahora provoca un error SQL real, con `try` por fuera y `with conn.transaction()` por dentro.
- **Ronda 2: APROBADO**, sin P0/P1. Los 3 P1 quedaron cerrados.
- **Notas P2 para el implementador (no bloquean):**
  - En la prueba del detalle 7, la consulta que reemplaza a `_SQL_HISTORIAL_PRUEBAS` debe llevar un `%s` (por ejemplo, `SELECT 1 FROM tabla_que_no_existe WHERE modo = %s`). Sin él, psycopg falla del lado del cliente y la prueba no toca Postgres.
  - El detalle 8 obliga a actualizar las dos aserciones de igualdad exacta de `valores_sugeridos` en `tests/test_meli_ads_campanas.py` (cerca de la línea 904).
