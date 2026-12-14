# AUTO-06: cierre y gracia de reactivación manual

Aprobado por David el 2026-12-14 («1 ok», «3 ... ok»). Este documento es el
PR de plan: no lleva código. El código va en un PR aparte.

## Objetivo

Cuando el dueño vuelve a encender una keyword o un product target que Orbit
pausó, Orbit espera 7 días y después puede pausarlo otra vez si sigue
calificando. Hoy no lo vuelve a pausar nunca. Además, AUTO-06 se cierra sin
automatizar reactivación ni limpieza.

## Cierre de AUTO-06 (evaluado el 2026-12-14 con datos de producción)

No se automatiza reactivación ni limpieza. Evidencia:

- **Pausas de Orbit.** En tres meses Orbit pausó 6 keywords/targets con
  `verify_ok` (4 US keyword, 1 MX keyword, 1 US product target). Cuatro
  fueron correctas: cero ventas o ACoS sobre el margen. El target 5892 tenía
  11 ventas con 22 % de ACoS, se pausó tras un mes malo y el dueño lo regresó
  a mano el 2026-12-14. No hay volumen que justifique reactivar en automático.
- **Pausa por producto (AUTO-03).** Pausó 2 productos (11 product ads, US)
  el 2026-12-08. Orbit no tiene ventas por SKU fuera de ads, así que «vuelve
  a vender» no se puede medir y no hay señal para reactivar.
- **Archivo de inertes.** El lote `inertes-2026-11-27` archivó 189 keywords
  (188 MX + 1 US), no 10. Habían gastado 379 MXN en 8 meses y 146 no tenían
  datos desde abril: archivar no ahorra nada. Es la misma conclusión de
  [BIDS 01](../../../plans/bids-01.md) del 2026-09-04: «higiene, no ahorro».
- **Pausados heredados.** En MX todo producto anunciado tiene un anuncio
  activo. De unas 290 keywords/targets heredadas en pausa con padres activos,
  solo 45 tienen datos desde abril y 7 tuvieron 1 o 2 ventas cada una. En US,
  72 productos no tienen anuncio activo (análisis aparte, fuera de AUTO-06).

Queda un solo pendiente de AUTO-06: arreglar la gracia (este plan).

## El defecto

`docs/APPLY.md` §3.3 (sellado 17) dice: gracia = 7 días desde
`reactivacion_manual.detectada_en`; durante la gracia el motor no vuelve a
cortar la entidad. El código no termina la gracia:

- `app/apply_revalidacion.py`, `revalida_pause`: tras el GET fresco en
  `ENABLED`, si la gracia está activa descarta; si no, y existe **cualquier**
  pausa propia verificada (`_SQL_PAUSE_PROPIO`, sin límite de fecha), inserta
  la detección con `ON CONFLICT DO NOTHING` y descarta. Pasados los 7 días la
  primera rama da falso y la segunda da verdadero para siempre: toda pausa
  posterior se descarta con `reactivacion_manual`.
- `reactivacion_manual` tiene PK en `ad_entity_id` y es append-only
  (`migrations/0002_apply.sql` §19). Una segunda reactivación (Orbit vuelve a
  pausar y el dueño vuelve a encender) nunca recibe su propia `detectada_en`.
  ai-review lo marcó en el PR #600 (F2 Medium) y no se corrigió.

Casos vivos:

- Keyword 4924 «arras para boda» (amazon_us): pausa de Orbit en la cola 81
  (`verify_ok`, 2026-11-30), el dueño la encendió hacia el 2026-12-06; nueva
  pausa en la cola 107 `pending_veto` hasta el 2026-12-16 09:40 UTC. Con el
  código de hoy se descarta y nunca vuelve a pausarse.
- Product target 5892 (amazon_us): pausa de Orbit en la cola 19 (decisión
  2736), revertida por el dueño con `POST /api/ads-optimizer/reversa/pause`
  (`apply_attempt` 613, `tipo='reversa'`, ok, 2026-12-14 21:01 UTC). Según
  `docs/evidencia/temporada-01/DISENO.md:1337`, la reversa del dueño cuenta
  como reactivación suya.

`reactivacion_manual` está vacía en producción (leído el 2026-12-14), así
que la migración no reescribe ninguna fila.

## Diseño

### Modelo

Una detección es un **evento**. La gracia corre 7 días desde la detección
más reciente. Una detección nueva solo cuenta si hay una pausa propia
verificada confirmada **después** de la detección más reciente (Orbit volvió
a pausar y alguien volvió a encender). La pausa revertida por temporada sigue
sin contar como propia: el regreso de temporada no es del dueño.

Todo se mide por entidad (`ad_entity_id`): el dueño enciende keyword por
keyword y la pausa de Orbit es por entidad.

Se compararon dos formas:

- **A (elegida).** `reactivacion_manual` pasa a ser un registro de eventos
  con PK `(ad_entity_id, detectada_en)`. La tabla sigue siendo la única dueña
  de «cuándo vimos al dueño encender». Sin columnas nuevas; el índice de la PK
  sirve para leer la última detección.
- **B (descartada).** Dejar la tabla igual y deducir la segunda detección del
  `discarded_at` de la cola. La reconciliación de huérfanas termina en
  `failed`, no en `discarded`, y temporada lee la tabla: la regla quedaría
  repartida en dos fuentes.

### Migración `0113_auto06_reactivacion_eventos.sql`

```sql
-- sonda-aplicada: SELECT (SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_index i CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum WHERE i.indrelid = 'public.reactivacion_manual'::regclass AND i.indisprimary) = ARRAY['ad_entity_id', 'detectada_en']
ALTER TABLE reactivacion_manual
    DROP CONSTRAINT reactivacion_manual_pkey,
    ADD CONSTRAINT reactivacion_manual_pkey PRIMARY KEY (ad_entity_id, detectada_en);
COMMENT ON TABLE reactivacion_manual IS '... un evento por detección ...';
```

Sin `BEGIN`/`COMMIT` (la aplica `desplegar.sh` con `psql -1`). Los triggers
append-only, el FK y los GRANT (INSERT solo `app_decide`) no cambian.

Reversa `0113_reversa_auto06_reactivacion_eventos.sql`, también sin
`BEGIN`/`COMMIT` (`comun.sh` la aplica con `psql -1 -f -`): si alguna
entidad tiene dos o más detecciones, se niega con `restrict_violation` y un
mensaje claro, porque la historia no se borra. Si no, restaura la PK en
`ad_entity_id` y el COMMENT de 0002.

**Contrato de vuelta atrás.** El código anterior a AUTO-06 no es seguro con
la PK compuesta: lee `detectada_en` sin orden y su `INSERT ... ON CONFLICT DO
NOTHING` ya no choca, así que agregaría una detección falsa e imborrable en
cada descarte, y temporada (`lecturas_historia`, `temporada_hoja`,
`recuperacion`) la leería como mano del dueño. Por eso:

1. Mientras ninguna entidad tenga dos detecciones (los primeros días tras el
   despliegue), `rollback.sh` revierte código y 0113 limpio: restaura el
   código y enseguida la reversa devuelve la PK de 0002.
2. Si ya hay una entidad con dos detecciones, **no se vuelve al código
   anterior**: la reversa se niega, `rollback.sh` deja `rollback_incompleto`
   (con el código viejo ya restaurado, `comun.sh` revierte código antes que
   migraciones) y hay que resolverlo como dice `docs/DEPLOY.md` (reversa
   bloqueada a propósito: decide el dueño) desplegando de inmediato un
   arreglo hacia adelante sobre el código de AUTO-06. Antes de correr
   `rollback.sh` se consulta en solo lectura
   `SELECT ad_entity_id FROM reactivacion_manual GROUP BY 1 HAVING count(*) > 1`.
   Si aun así se corrió, `rollback_incompleto` bloquea todo `desplegar.sh`
   hasta destrabar `ultimo.env` según `docs/DEPLOY.md`.
   `rollback.sh` solo revierte 0113 mientras el despliegue de AUTO-06 sea el
   último del diario; después de cualquier otro despliegue ya no la toca. La
   receta revierte código antes que migraciones (P2 general, también para
   0111): seguimiento en el issue #903.

### Escritores (dos, una sola regla)

Una función en `app/apply_revalidacion.py`:

```python
def detecta_reactivacion(conn: psycopg.Connection, ad_entity_id: int) -> bool:
    """Inserta la detección si hay una pausa propia verificada posterior a la
    última detección. True = detección nueva (gracia nueva)."""
```

Un solo `INSERT ... SELECT ... WHERE EXISTS (...) ON CONFLICT DO NOTHING
RETURNING detectada_en`. El `EXISTS` es el `_SQL_PAUSE_PROPIO` de hoy más
`da.confirmed_at > COALESCE((SELECT max(detectada_en) FROM reactivacion_manual
WHERE ad_entity_id = %s), '-infinity')`. `confirmed_at` y `detectada_en` salen
del reloj de la base (`now()`), así que se comparan en el mismo reloj.

- `revalida_pause`: tras el GET en `ENABLED`, (1) gracia activa →
  `reactivacion_manual`; (2) `detecta_reactivacion` → `reactivacion_manual`;
  (3) si no, sigue la regla de pausa de hoy. `_pause_propio_verificado` y el
  `_SQL_INSERT_REACTIVACION` sueltos se borran; el parámetro inyectable
  `pause_propio_fn` pasa a `detecta_reactivacion_fn` y se migran sus
  llamadores: `apply_cola._revalida_pause` y sus re-exportaciones
  (`_SQL_PAUSE_PROPIO`, `_SQL_INSERT_REACTIVACION`,
  `_pause_propio_verificado`), los `monkeypatch` de
  `tests/test_pause_economica.py`, `pause_propio_fn` en
  `tests/test_temporada01_d.py` y la llamada directa de
  `tests/test_temporada01_f.py`, que pasa a `detecta_reactivacion` y sigue
  probando la exclusión de temporada.
- `apply_harvest_reconciliacion._reconcilia_pauses` (huérfana `applying` leída
  `ENABLED`): llama a la misma función en lugar de su copia del SQL. Si la
  única pausa propia ya tenía detección, no abre gracia nueva: Amazon
  simplemente no aplicó el PUT. La importación va dentro de la función si el
  orden de módulos lo exige (ya lo hace con `apply_cola`).
- `_gracia_activa` lee `SELECT max(detectada_en) ...`. Sin filas, `max`
  devuelve una fila con `NULL`: la guarda es `ultima is not None`, no
  `fila is not None` (hoy toda entidad de producción está sin filas).

### Documentos del PR de código

`docs/APPLY.md` §3.3 y la fila de pausa `applying` de §6.1, y
`docs/DATABASE.md` (`reactivacion_manual`): PK compuesta, gracia desde la
detección más reciente y una detección nueva por reactivación.

### Lectores (ya tratan cada fila como evento, sin cambio de código)

- `app/temporada_io.py:493` (`sql_pausas_de_baja`): `NOT EXISTS` una
  detección posterior a `applied_at`. Con varias filas significa lo mismo.
- `app/lecturas_historia.py:44` y `:102`: cada detección es una «mano del
  dueño» fechada para temporada. Más eventos reales = historia correcta.
- `app/optimizer/caso.py` y `app/optimizer/temporada_hoja.py`: consumen esos
  eventos ya tipados (`origen='reactivacion_manual'`); sin cambio.
- `migrations/0079*`: no leen `reactivacion_manual`.

### Pausa por producto (S17, `reactivacion_manual_amazon`)

No tiene el defecto. `v_anuncio_regresado` mira solo el **último** retiro de
cada product ad (`DISTINCT ON ... ORDER BY retirado_el DESC`). La gracia corre
desde la reposición de ese retiro (`productos_io._motivo_fuera`,
`GRACIA_REGRESADO`). Un retiro nuevo de Orbit deja atrás la reposición
anterior y una reactivación nueva crea su propia reposición. No se toca.

## Matriz de fallos

| Frontera | (1) Nivel | (2) Timeout/429/500, 401/403, vacío | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba |
|---|---|---|---|---|---|
| GET fresco de estado en `revalida_pause` | Entidad | Transitorio: `AdsApiError` → `sin_respuesta`, la fila sigue `released` y se reintenta; no se escribe detección (el GET va antes). 401/403: `propaga_aborto` corta el ciclo sin marcar nada. Respuesta sin la fila: estado ≠ `ENABLED` → `entidad_no_viva` (sin cambio) | — | Las filas `shadow` se descartan con `modo_no_live` antes del GET: la detección solo nace en `live` | T1, T2 |
| Escritura de la detección | Entidad | Error de base: la sentencia única no deja nada a medias; el ciclo falla y el siguiente repite | — | Reinicio entre la detección y el `discarded`: el barrido siguiente ve la gracia activa y descarta con el mismo motivo. Correr dos veces: la segunda no encuentra pausa posterior a la detección y no inserta | T2 (idempotencia dentro de la gracia) |
| Concurrencia | Entidad | — | Dos ciclos de la misma plataforma no corren a la vez (`ads_optimizer_lock`, `cycle.job_key_de`). Si coincidieran, a lo sumo dos detecciones con milisegundos de diferencia: la gracia sale de la última (P2) | — | — |
| Reconciliación de pausa `applying` huérfana | Entidad | Lectura ambigua: se salta y reintenta (sin cambio). `ENABLED`: `failed` y detección solo si hay pausa propia posterior a la última detección | — | Reinicio: la fila sin sello sigue `applying` y se reconcilia en el ciclo siguiente (sin cambio) | T3 |
| Temporada (pieza vecina) | Entidad | — | Pausa revertida por temporada: no cuenta como propia (exclusión de hoy). `sql_pausas_de_baja` y `lecturas_historia` aceptan varias filas. Temporada apagada: no interviene | — | Suites `tests/test_temporada01_*.py` en verde |
| Despliegue y vuelta atrás | Base | — | Migración antes que código (`desplegar.sh` pasos 4 y 5) sin ciclo corriendo, así que el código viejo no corre sobre la PK nueva al desplegar. Vuelta atrás: ver «Contrato de vuelta atrás»; con dos detecciones en una entidad no se vuelve al código anterior | — | T4 |

## Pruebas

Cada una nombra la función de entrada real. Las que fallan hoy se muestran en
el PR de código fallando contra `origin/master` y pasando con el cambio.

- **T1** `apply_cola.libera_vencidos` (`tests/test_apply_cola.py`): detección
  con más de 7 días y sin pausa propia posterior → la pausa se aplica (PUT
  enviado, cola `applied`). **Falla hoy** (descarta con
  `reactivacion_manual`).
- **T2** `libera_vencidos`: segunda reactivación. Pausa propia, detección
  hace 20 días, otra pausa propia hace 10 días y la keyword `ENABLED` →
  segunda fila de detección y descarte; dentro de esa gracia, otro corte se
  descarta sin tercera fila. **Falla hoy.** El test actual de la sección 13
  (de 0 a 1 detección e idempotencia dentro de la primera gracia) se queda.
- **T3** `apply_harvest_reconciliacion.reconcilia_harvest`
  (`tests/test_apply_harvest.py`): huérfana `ENABLED` cuya única pausa propia
  ya tiene detección → `failed` sin detección nueva. Corre sobre la PK
  compuesta, así que falla con el SQL viejo.
- **T4** esquema (`tests/test_apply_schema.py`, en bases temporales propias):
  la sonda da `f` → `t` → `f`; con 0113 dos detecciones de la misma entidad
  se aceptan y `UPDATE` sigue prohibido; la reversa se niega con dos filas y,
  con una, restaura la PK.
- Los `_db_temporal` de `tests/test_apply_cola.py`,
  `tests/test_apply_harvest.py` y `tests/test_cycle_apply.py` aplican 0113,
  para que T1-T3 y las suites de temporada corran con el esquema de
  producción.
- Se corren además `tests/test_pause_economica.py`,
  `tests/test_temporada01_*.py`, `tests/test_ola_a1_invariantes.py`,
  `tests/test_schema.py` y `tests/test_apply_producto.py`. CI (Linux) corre
  la suite completa; en la Mac algunas pruebas fallan en falso por el reloj
  de colima.

## Qué pasa con los casos vivos tras desplegar

- 4924: la cola 107 se revalida el 2026-12-16 09:40 UTC → `ENABLED`, pausa
  propia del 2026-11-30 sin detección → detección y descarte. Gracia hasta el
  2026-12-23. La primera pausa que se libere después, si sigue calificando,
  se aplica.
- 5892: si vuelve a gastar sin vender, la primera pausa que se libere abre la
  gracia y la siguiente, pasados 7 días, se aplica.

## Despliegue

Por la receta de `docs/DEPLOY.md` con el SHA mergeado:
`desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh`. La sonda de 0113 debe
dar `t`. Comprobación posterior de solo lectura:
`SELECT * FROM reactivacion_manual` y el desenlace de la cola 107.

## Fuera de alcance (P2)

- Durante la gracia el motor sigue proponiendo pausas que la revalidación
  descarta (y avisa al encolar). Es el comportamiento de hoy.
- Iniciar la gracia en el instante de la reversa del dueño desde Orbit, en
  vez de en la siguiente revalidación.
