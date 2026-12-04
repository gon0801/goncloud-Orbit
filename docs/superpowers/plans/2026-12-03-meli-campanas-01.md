# Plan de implementación: MeLi Campañas 01 (a qué campaña va cada publicación y prueba para las que no venden)

- **Diseño aprobado:** [docs/superpowers/specs/2026-12-02-meli-campanas-01-design.md](../specs/2026-12-02-meli-campanas-01-design.md). Manda el diseño; este plan lo parte en bloques.
- **Veredicto independiente previo al código:** **Gemini 4 Neon: APROBADO** en la ronda 3, sin P0/P1 (sección «Revisión» al final).
- **Base verificada (2026-12-03):** `origin/master` `4b2dec1a`. Última migración `0106_meli_ads_01.sql`. `app/meli_ads/politica.py` mide 1131 líneas, igual a su tope en `tests/test_architecture.py:116`. Los módulos nuevos tienen tope de 900 (`MAX_LINEAS_MODULO`). En producción, MELI ADS 01 está en `live` desde el 2026-11-29 con 5 `incluir_publicacion`, 1 `pausar_fuga_30d` y 1 `subir_presupuesto` abiertas.
- **Alcance innegociable:** Orbit **solo propone**, igual que MELI ADS 01. No escribe en Mercado Libre ni manda avisos por Telegram. Una persona aplica cada propuesta en el panel.

## Decisiones cerradas por David

1. Dos campañas por margen. Grupo alto (margen ≥ 40 %): `CORE_PROFIT_ARRAS` (`356150418`), ROAS 4.5. Grupo medio (margen < 36 %): `NEW_LAUNCH_ARRAS` (`356150422`), ROAS 6.0. Entre 36 % y 40 %, cada publicación se queda donde está.
2. Las publicaciones sin ventas también se impulsan, dentro de esas dos campañas y sin campaña aparte.
3. Los números de la prueba salen de los datos (`docs/evidencia/meli-campanas-01/prueba.py`). David delegó esa decisión.

## Reglas de AGENTS.md que este plan fija por escrito

- **Regla 2 (un número, una fuente) y regla 3 (faltante = `None`).**
  - **Gasto de referencia de un anuncio:** mediana de `cost` de los días con `prints > 0` de todos los anuncios, en los últimos 60 días cerrados (`DIAS_CONTEXTO`). Para eso `_SQL_METRICAS_ANUNCIO` (`app/meli_ads/ciclo.py:62`) agrega la columna `prints` y la fila diaria de `politica.py` (línea 133) agrega el campo `prints`. Hoy da $38 (`prueba.out.txt`, 63 días). Sin días o con mediana 0 vale `None`: motivo `gasto_referencia_no_disponible` y no se abre ninguna prueba.
  - **Presupuesto sin gastar:** suma de `budget` de las campañas activas menos el gasto promedio de los 7 días cerrados. Se calcula en cada ciclo; no es constante.
  - Si falta un dato, el ciclo se abstiene con un motivo de `MOTIVOS_INDETERMINADOS`.
  - Solo dos números del diseño son constantes con procedencia en un comentario: `CLICS_PRUEBA = 260` (95 % con 1 venta cada 86 clics) y la histéresis 40/36.
- **Regla 4.**
  - Montos en `Decimal` y `Dinero` MXN, como en `politica.py`.
  - Nada de `float`.
- **Regla 6 (pausar exige 10 días de maduración).** Para proponer `terminar_prueba` se cumplen tres condiciones:
  - Pasaron al menos 10 días desde el inicio de la prueba.
  - El día en curso se descarta.
  - El $0 de ventas se confirma contra el agregado de 30 días del API, como hace `_pausar_fuga`.
- **Regla 8.** Antes de fijar cada invariante, el implementador corre en producción, como `orbit_read`, el `SELECT` que confirma su forma.
  - `docs/evidencia/meli-campanas-01/extraer.sh` ya contiene las consultas de margen, catálogo, anuncios, campañas y ventas.
  - Cada `SELECT` nuevo se pega en el PR.
- **Regla 9.** Cada prueba de regresión falla primero contra `master`. La salida de ese fallo va en el PR.
- **Topes de tamaño (`tests/test_architecture.py`).**
  - Techos exactos vigentes: `politica.py` 1131, `config_write.py` 918, `etiquetas.py` 1112. Módulo nuevo: hasta 900 (`MAX_LINEAS_MODULO`).
  - La lógica nueva va en `app/meli_ads/campanas.py`. `_incluir_publicacion`, `_impacto_inclusion` y su cupo se mudan ahí desde `politica.py`: `campanas.py` queda como único dueño de «qué publicación entra a qué campaña», y el techo de `politica.py` baja a su nuevo tamaño.
  - `config_write.py` (validación del mapa) y `etiquetas.py` (3 tipos nuevos en `TIPO_PROPUESTA_MELI`) crecen. Su techo sube exactamente las líneas agregadas, con el comentario del precedente: «MELI CAMPAÑAS 01: … +N exacto sobre X».
  - `campanas.py` lleva su propio candado de pureza, igual a `test_meli_ads_politica_es_pura`.
- **Sin mapa configurado** (la clave `meli_campanas` no existe en `config_version`, como hoy en producción y en las pruebas actuales): `Entrada.mapa` vale `None`. La inclusión funciona exactamente como hoy, sin destino. No hay `mover_campana` ni pruebas, y el motivo es `mapa_no_configurado`. Así, las pruebas actuales de `incluir_publicacion` (`tests/test_meli_ads_politica.py`, que llaman `evaluar_meli_ads` sin mapa) siguen verdes sin tocarlas. Un mapa configurado que no se puede leer es distinto: motivo `mapa_no_disponible`, que no abre ni cierra propuestas que dependan del destino.

## Estructura de archivos

| Archivo | Acción | Responsabilidad |
|---|---|---|
| `migrations/0107_meli_campanas_01.sql` | Crear | `CHECK` de `meli_ads_propuesta.tipo` con 3 tipos nuevos: `mover_campana`, `iniciar_prueba` y `terminar_prueba`. Lleva `-- sonda-aplicada:` y un `DO $$` que lo comprueba |
| `migrations/0107_reversa_meli_campanas_01.sql` | Crear | Vuelve al `CHECK` de 4 tipos. Antes falla con un mensaje claro si existen filas de los tipos nuevos |
| `app/etiquetas.py` | Modificar | `TIPO_PROPUESTA_MELI` suma `mover_campana` («Cambiar de campaña»), `iniciar_prueba` («Probar publicación sin ventas») y `terminar_prueba` («Terminar prueba sin ventas»). Techo +3 exacto |
| `app/cli.py` | Modificar | Subcomando `meli-campanas-mapa --alto ID:ROAS --medio ID:ROAS [--corte-sube 40 --corte-baja 36]`. Escribe con `ORBIT_DSN_ADMIN` por `guarda_config`, igual que `meli-ads-modo` (`app/cli.py:220`). Es el único escritor del mapa |
| `app/config_write.py` | Modificar | Clave `meli_campanas` en `config_version`: `{alto: {campaign_id, roas}, medio: {campaign_id, roas}, corte_sube: 40, corte_baja: 36}`. `proxima_config` rechaza: grupo faltante, `campaign_id` vacío o repetido, ROAS fuera de 1 a 35, `corte_baja >= corte_sube` |
| `app/meli_ads/campanas.py` | Crear | Puro. `asignar(foto, mapa) -> tuple[Destino, ...]`, la inclusión mudada desde `politica.py`, `mover_campana`, `iniciar_prueba` y `terminar_prueba` |
| `app/meli_ads/politica.py` | Modificar | Pierde la inclusión. `_pausar_fuga` recibe `items_en_prueba` y devuelve `en_prueba` sin proponer. No crece |
| `app/meli_ads/ciclo.py` | Modificar | Lee el mapa, los clics desde el inicio de cada prueba, el historial completo de pruebas, el presupuesto vigente y el gasto de 7 días. Persiste aperturas y cierres de los tipos nuevos |
| `app/meli_ads/lectura.py` y la proyección de `/cortes` | Modificar | Cada propuesta nombra su campaña en lenguaje llano |
| `tests/test_meli_ads_campanas.py` | Crear | Las pruebas de la matriz (sección 8 del diseño) sobre `ejecutar_ciclo_meli_ads` y `cambia_modo_meli_ads` |
| `.cursor/skills/verify-orbit/features/cortes.md` | Modificar | Selectores y textos nuevos de `/cortes` |

## Bloques (en serie; cada uno termina en una comprobación)

### Bloque A: migración, mapa y lógica pura (PR 1)

lane: codigo
despliegue: ninguno

1. **Forma en producción.** Correr como `orbit_read` el `SELECT` del `CHECK` vigente: `pg_get_constraintdef` de `meli_ads_propuesta`. Pegar la salida en el PR.
2. **Migración.** Crear la 0107 y su reversa. Agregar pruebas de esquema:
   - Un tipo nuevo se inserta.
   - Un tipo inventado se rechaza.
   - La reversa vuelve atrás sin filas nuevas y falla con un mensaje claro si existen.
3. **Mapa en `config_write` y su CLI.** Agregar la validación en `proxima_config` (pura) y el subcomando `meli-campanas-mapa`, que llama a `guarda_config`. Una prueba de rechazo por cada regla de la tabla y una prueba del CLI contra la base de pruebas.
4. **`campanas.py`.**
   - Mudar la inclusión desde `politica.py` sin cambiar su comportamiento: las pruebas actuales de `incluir_publicacion` siguen verdes.
   - Implementar la sección 6 del diseño:
     - Histéresis 40/36.
     - Un anuncio quieto se mueve en cuanto es elegible; uno que corre, como máximo cada 30 días.
     - La prueba:
       - Cupo según el presupuesto sin gastar.
       - Fin por 260 clics sin las tres señales de venta.
       - 10 días de maduración, con el día en curso descartado.
       - Una sola prueba por publicación.
       - La fuga no aplica a las publicaciones en prueba.
   - Candado de pureza para `campanas.py`.
   - Tope de `politica.py` en `tests/test_architecture.py` reducido a su nuevo tamaño.

**Acepta:**
- `uv run --frozen python -m pytest -q tests/test_architecture.py tests/test_meli_ads_*.py` pasa.
- La salida del fallo previo contra `master` va en el PR (regla 9).
- `ruff check app tests tools` queda limpio.

### Bloque B: ciclo, lecturas y matriz de fallos (PR 1, mismo PR que A)

lane: codigo
despliegue: ninguno

1. **`ciclo.py` lee:**
   - El mapa vigente, o `None` si la clave no existe.
   - `prints` en `_SQL_METRICAS_ANUNCIO`, para el gasto de referencia.
   - Para cada publicación en prueba, sus filas diarias desde el inicio de la prueba **sin el corte de 30/60 días**: `clicks`, `cost`, `total_amount` y `direct_amount`, con la última foto de cada día cerrado en `America/Mexico_City` (`v_meli_ads_anuncio_latest`). Una venta, incluso indirecta, de hace más de 30 días sigue contando: una prueba con una pausa larga por stock no se termina por error.
   - Todos los `iniciar_prueba` y `terminar_prueba` de `meli_ads_propuesta`, sin el corte de 90 días.
   - El presupuesto de las campañas activas (`v_meli_ads_campana_estado_actual`).
   - El gasto de los últimos 7 días cerrados.
   - Cada lectura nueva se confirma antes con su `SELECT` (regla 8).
2. **Cierres (con mapa configurado):**
   - `incluir_publicacion` y `mover_campana` quedan `aplicada_observada` solo cuando el anuncio corre en la campaña pedida. Hoy `_aplicada` (`politica.py:919`) da por aplicada una `incluir_publicacion` con cualquier `ad_status == "active"`, y `politica.py:711` cierra como `obsoleta` (`anuncio_no_detenido`) una abierta activada en otra campaña. Esas dos reglas cambian para estos tipos.
   - Si el anuncio se activó en otra campaña, una `incluir_publicacion` abierta pasa a `obsoleta` con motivo `activada_en_otra_campana` y el mismo ciclo abre `mover_campana` hacia la campaña pedida.
   - `iniciar_prueba` queda `aplicada_observada` en cuanto el anuncio corre, **en cualquier campaña**: ahí empieza la prueba y desde ahí se cuentan sus clics. Si corre en otra campaña, el mismo ciclo abre un `mover_campana` normal hacia la pedida, y la prueba sigue contando durante y después del movimiento. Así el historial de pruebas solo necesita los cierres de `iniciar_prueba` y `terminar_prueba`, sin marcas en `contexto`.
   - `terminar_prueba` queda `aplicada_observada` cuando el anuncio aparece `paused`.
   - Una abierta cuyo destino ya no coincide con el mapa pasa a `obsoleta` y se reabre en el mismo ciclo con el destino correcto.
   - Sin mapa configurado, `incluir_publicacion` cierra como hoy.
3. **Motivos indeterminados nuevos:** `historial_no_disponible`, `mapa_no_disponible` y `gasto_referencia_no_disponible`. Ninguno abre ni cierra propuestas. `mapa_no_configurado` no es indeterminado: deja la inclusión como hoy.
4. **Pruebas:** las de la columna (5) de la matriz de la sección 8 del diseño, todas por la entrada real: `ejecutar_ciclo_meli_ads`, `cambia_modo_meli_ads`, `ingestar_meli_ads` y `proxima_config`.

**Acepta:**
- Las pruebas de la matriz pasan, y fallan contra `master` donde aplica.
- `uv run --frozen python -m pytest -q` (suite completa) queda sin regresiones nuevas. Los fallos previos se anotan en el PR comparando contra `master` en el mismo entorno.

### Bloque C: `/cortes` dice la campaña (PR 2)

lane: codigo
despliegue: ninguno

1. **Texto de cada propuesta en `/cortes`:**
   - Inclusión: «Activa esta publicación en la campaña CORE_PROFIT_ARRAS».
   - Movimiento: «Pásala de SCALE_ML_ARRAS a CORE_PROFIT_ARRAS».
   - Prueba: «Pruébala en CORE_PROFIT_ARRAS: no ha vendido y hay presupuesto sin usar».
   - Fin de prueba: «Pausa este anuncio: recibió 260 clics y no vendió».
2. **Campaña destino pausada:** mostrar una sola línea, por ejemplo «NEW_LAUNCH_ARRAS está pausada: actívala con ROAS 6 para que Orbit pueda mandar publicaciones ahí». Así se atiende la queja original de David: hoy Orbit no dice en qué campaña y propone activar en campañas apagadas.
3. **Revisión de textos:** se leen como usuario final, sin jerga (memoria `textos-de-pantalla-sin-jerga`).
4. **Ficha de verify-orbit:** actualizar `features/cortes.md`.

**Acepta:** `.cursor/skills/verify-orbit/helpers/orbit-verify` con `launch`, `doctor` y `drive-*` sobre `/cortes`. Las capturas van en el PR.

### Bloque D: despliegue

lane: despliegue
despliegue: tools/despliegue/desplegar.sh

1. **Auditoría del conjunto:** antes de desplegar, un modelo distinto al implementador audita el diff de PR 1 y PR 2 contra la base. Sus P0/P1 siguen la política de rondas.
2. **Migración 0107 con el procedimiento sellado:**
   - Respaldo `backups/schema-pre-0107-<fecha>.sql` con `pg_dump --schema-only`.
   - `psql --single-transaction -v ON_ERROR_STOP=1`.
   - Verificación como `orbit_read` y desde el contenedor `app`.
3. **Código:** `tools/despliegue/desplegar.sh` y después `tools/despliegue/checklist.sh`.
4. **Mapa inicial con el CLI del bloque A:** `meli-campanas-mapa --alto 356150418:4.5 --medio 356150422:6.0`, en el contenedor `app`, con `ORBIT_DSN_ADMIN`. Nunca con SQL a mano.
5. **Comprobación en el ciclo siguiente**, con lecturas de solo lectura como `orbit_read`:
   - La corrida termina `ok`.
   - Las 5 `incluir_publicacion` abiertas pasaron a `obsoleta` y se reabrieron con su campaña.
   - Hay a lo sumo las pruebas que paga el presupuesto sin gastar.
   - No hay ninguna `pausar_fuga_30d` sobre una publicación en prueba.
   - `/cortes` muestra la campaña.
   - La evidencia queda en `docs/evidencia/meli-campanas-01/despliegue/`.
   - **Reversión esperada (MELI CAMPANAS 02, detalle 13).** Antes del primer
     ciclo que cree un tipo nuevo, la reversión es `tools/despliegue/rollback.sh`
     más la reversa de `0107`. Después de ese ciclo, la reversa de `0107` se
     niega a correr y eso es lo esperado: la marcha atrás es **solo de código**
     con `rollback.sh` y el `CHECK` ampliado se queda. El código anterior es
     compatible con ese `CHECK` (no crea esos tipos) y deja abiertas, sin
     tocarlas, las propuestas de tipos que no conoce.

**Acepta:** el checklist pasa y la evidencia del ciclo posterior queda en el repo.

## Revisión

**Gemini 4 Neon (`gemini-4-neon`, esfuerzo `xhigh`), autor del plan Claude Opus 5.5. Veredicto: APROBADO en la ronda 3, sin P0/P1.** Revisó el plan contra `AGENTS.md`, la «Compuerta de plan» del coordinador y el código vigente.

- **Ronda 1, CAMBIOS REQUERIDOS (6 P1):**
  1. Gasto diario sin columna `prints`.
  2. Techos exactos de `config_write.py` y `etiquetas.py`.
  3. Cierres de `incluir_publicacion` al activarse en otra campaña.
  4. Sin CLI para sembrar el mapa.
  5. Ventas indirectas de más de 30 días.
  6. Pruebas actuales sin mapa.

  Los 6 se corrigieron en `75a06a35`.
- **Ronda 2:** los 6 quedan CERRADOS. Abrió 1 P1 nuevo: una marca en `contexto` que el ciclo no lee. Se corrigió en `1b740bbf`.
- **Ronda 3:** CERRADO, sin P0/P1 nuevos. **APROBADO.**

**Nota P2 para el bloque B:** alinear `_aplicada` y `_condicion_sigue` de `iniciar_prueba` con el mismo criterio de activación (`ad_status == "active"`). Así no se cierra como `obsoleta` si alguien la activa dentro de una campaña pausada.

El diseño tuvo antes cuatro rondas propias con Neon; ver su encabezado.
