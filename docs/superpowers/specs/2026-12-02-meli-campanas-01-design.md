# MELI CAMPAÑAS 01: qué campañas de Mercado Libre tener activas y a cuál va cada publicación

Estado: **diseño y prototipo, sin código de Orbit** (v2). Revisión independiente de Gemini 4 Neon: ronda 1 con cambios requeridos; ronda 2 **APROBADO**, sin P0/P1, y sus 2 notas P2 incorporadas. Ronda 3, solo sobre la ventana de lanzamiento: 3 P1 (salida sin fuente de edad, cupo de inclusión que nunca le tocaba, lectura fallida que cerraba abiertas) y 1 P2; corregidos rediseñando la ventana sobre `date_created`. Después David pidió que también se puedan impulsar las publicaciones sin ventas: la ventana se reemplazó por la prueba de la sección 6, que ya no necesita `date_created`. Ronda 4, solo sobre la prueba: 4 P1 (una pausa genérica que habría cortado a MLM2735443771, que vende de forma indirecta; días sin estado de campaña ni reinicio; pruebas repetidas sin límite; reutilizar `pausar_fuga_30d` cruzaba su cooldown) y 3 P2. Se corrigieron con dos tipos propios, `iniciar_prueba` y `terminar_prueba`. Neon no volvió a revisar esas correcciones: se revisan en el PR del código.
Datos: lecturas de producción con `orbit_read`, 63 días cerrados (del 2026-09-30 al 2026-12-01).

Prototipo reproducible en `docs/evidencia/meli-campanas-01/`:
1. `extraer.sh` regenera los CSV en solo lectura. Esos CSV no se versionan: son datos de producción por publicación.
2. `prototipo.py` imprime cada hecho y cada porcentaje que cita este plan.
3. `asignacion.py` asigna cada publicación a su campaña.
4. `prueba.py` mide los números de la prueba para publicaciones sin ventas.

Plan de implementación por bloques: [`docs/superpowers/plans/2026-12-03-meli-campanas-01.md`](../plans/2026-12-03-meli-campanas-01.md).

Las salidas del 2026-12-02 están en los `.out.txt`. El margen se lee igual que en MELI ADS 01 (`_SQL_MARGENES` tras #837): la última fila S4 de cada publicación, solo si está `disponible`.

## 1. Qué decide este plan

1. Cuántas campañas de Product Ads conviene tener activas y con qué ROAS objetivo (`ACoS = 100 / ROAS`).
2. A qué campaña va cada publicación y en qué momento se mueve.
3. Si conviene una sola campaña.

El PR #838 (revertido en #840) elegía una campaña destino entre las existentes sin un plan detrás. Este diseño fija primero la estructura.

## 2. Hechos medidos (todos salen de `prototipo.out.txt`)

| Hecho | Dato |
|---|---|
| Peso de los anuncios | $184,928 de $232,733 de venta en Mercado Libre (79 %) vinieron por anuncios |
| Publicaciones que gastaron | 12 de 79; **10 de esas 12 están hoy en `hold`** (sin stock) y explican $161,968 de la venta por anuncios |
| Última semana (desde el 30-nov) | $940 de gasto, 4 publicaciones con gasto |
| SCALE_ML_ARRAS | $444.8/día con presupuesto de $468; ACoS 28.2 % (32.4 % contando solo venta directa); meta 28.6 % |
| CORE_PROFIT_ARRAS | $240.6/día con presupuesto de $240; ACoS 17.7 % (22.3 % solo directa); meta 22.2 % |
| Ganancia por peso gastado | CORE_PROFIT **1.56** (1.03 solo directa); SCALE_ML **0.80** (0.57 solo directa) |
| NEW_LAUNCH_ARRAS y Hot Sale | pausadas, $0 en 63 días |
| Anuncios cuya campaña no está en el listado (301621274) | 21 `idle` (según Mercado Libre, sin campaña) y 3 `hold` |
| Margen S4 vigente | 70 publicaciones; 51 elegibles hoy (stock ≥ 10, margen ≥ 25 %) |
| Margen de las 51 | 8 entre 28 y 33 %, 43 entre 42 y 59 %, ninguna entre 33 y 42 % |

Lectura:
- **El presupuesto topa.** Las dos campañas activas gastaron todo su presupuesto. La de meta baja (CORE_PROFIT, sobre productos de margen 47 a 55 %) dejó el doble de ganancia por peso que la de meta alta.
- **El freno mayor hoy es el stock**, no la estructura.
- **La estructura está desordenada:** las metas no siguen al margen, NEW_LAUNCH está pausada con 37 anuncios y 21 anuncios no están en ninguna campaña.

## 3. Reglas de Mercado Libre que condicionan el diseño

Fuentes oficiales leídas el 2026-12-02 (vendedores.mercadolibre.com.mx «aprender» y developers.mercadolibre.com.mx «product-ads … lectura»).

- **Campañas y movimientos.** Una publicación está en una sola campaña. Se mueve en el panel con «Mover a una campaña».
- **Meta de la campaña.** Hoy se fija un ROAS objetivo de 1x a 35x, que reemplazó al ACoS; `acos_target` solo se publicó hasta el 30-mar-2026. Mercado Libre puja solo, según el ROAS y la relevancia.
- **Presupuesto.** Es el promedio diario de un presupuesto mensual. La API expone `lost_impression_share_by_budget`.
- **Recomendación oficial:** campañas manuales de 15 a 30 anuncios de precio y margen parecidos, y unos 30 días para que una campaña se estabilice.
- **Estados de un anuncio:**
  - `idle`: disponible, pero en ninguna campaña.
  - `hold`: detenido por la publicación, en general por falta de stock.
- **No confirmado:**
  - Si mover una publicación reinicia su aprendizaje.
  - Si hay un endpoint vigente para moverla por API. Los GET heredados de `/advertising/product_ads/items` dan 404 desde el 27-may-2026.

## 4. Opciones comparadas

Modelo (`prototipo.py`): la venta por anuncios crece con el ACoS objetivo según una elasticidad `e`, y la ganancia es `venta × (margen − ACoS)`.
- **Sin tope de presupuesto**, el ACoS óptimo de cada publicación es `margen × e / (1 + e)`, proporcional a su margen.
- **Con el presupuesto topado**, conviene la meta más baja que todavía gaste el presupuesto. Cada peso rinde `margen / ACoS − 1`, así que subir la meta solo encarece cada venta.

`e` no se conoce, así que se prueba entre 0.6 y 2.5. El porcentaje es la parte de la ganancia ideal que logra cada estructura; ideal = una meta a la medida de cada publicación, con el mismo presupuesto.

| Escenario | 1 campaña | 2 por margen | 3 por margen |
|---|---|---|---|
| Sin tope, 51 elegibles, peso con piso | 87.7–98.3 % | 96.8–99.6 % | 99.1–99.9 % |
| Sin tope, pesos iguales | 89.1–98.5 % | 96.8–99.6 % | 99.1–99.9 % |
| Sin tope, incluyendo las 10 ganadoras sin stock (peso observado, sin piso) | 93.2–99.1 % | 98.4–99.8 % | 99.7–100 % |
| **Con tope** (presupuesto = 50 % y 80 % del gasto óptimo sin tope; e = 1 y 1.5) | 93.0–96.8 % | **98.7–99.3 %** | — |

El corte de 2 grupos cae en 33 %. Las excepciones son e = 2.5, y el tope de 80 % con e = 1.5, donde cae en 43 %. Con el corte en 43 %, las 2 publicaciones de 42 % caen al grupo medio, así que no es idéntico al de 33 %. El plan usa la histéresis 40/36 % (sección 6), que las deja en el grupo alto.

Descartes:
- **Una sola campaña:** pierde de 1 a 12 % según el escenario. Con una sola meta, Mercado Libre reparte el gasto por ROAS sin saber del margen.
- **Sacar de anuncios los productos de margen bajo:** también se descarta. El set con cofre (33 %) vendió $20,471 con ACoS de 17 %.
- **Partir el grupo alto por precio** (lo proponía la v1 de este plan): no cambia la meta y divide un presupuesto que ya topa. En el modelo aporta 0. Solo se haría si el grupo pasa de 30 anuncios activos (sección 6).
- **Campaña automática:** maneja el ROAS por su cuenta y no conoce nuestro margen.

## 5. Recomendación (v2)

Dos campañas activas. Se reutilizan las existentes por su historia:

| Grupo | Campaña | Quién entra | ROAS (ACoS) | Hoy entran |
|---|---|---|---|---|
| Margen alto | CORE_PROFIT_ARRAS (su meta actual) | margen ≥ 40 % | 4.5 (22.2 %) | 15 con ventas, más las que estén en prueba |
| Margen medio | NEW_LAUNCH_ARRAS (se reactiva) | margen de 25 a 36 % | 6.0 (16.7 %) | 5 con ventas, más las que estén en prueba |

- **SCALE_ML_ARRAS se pausa** cuando sus anuncios pasen a CORE_PROFIT. Sus 3 ganadoras están en `hold` y se mueven al volver a tener stock.
- **Hot Sale** queda pausada para fechas especiales.
- **Por qué CORE_PROFIT para el grupo alto:** su meta de 22.2 % sobre productos de margen alto es la que más ganancia dejó por peso (1.56 contra 0.80). Con el presupuesto topado, el modelo pide metas de 12 a 17 % para el grupo medio y de 17 a 27 % para el alto.
- **Las metas solo suben si una campaña deja de gastar todo su presupuesto.** La palanca es el presupuesto. La regla `subir_presupuesto` de MELI ADS 01 ya lo sube un 20 % cuando la campaña topa con un ACoS bajo su margen.
- **Presupuesto inicial:** los $708 diarios de hoy, unos $600 al grupo alto y $100 al medio.

Asignación de hoy (`asignacion.out.txt`):

| Publicaciones | Qué pasa |
|---|---|
| 15 | al grupo alto: 14 «mover y activar» (8 vienen de NEW_LAUNCH, 4 sin campaña, 2 de SCALE_ML) y 1 «se queda» (MLM2735443771, que ya corre en CORE_PROFIT) |
| 5 | al grupo medio (3 «activar aquí», 2 «mover y activar») |
| 25 | esperan: 17 publicaciones pausadas o sin stock, 6 sin margen S4 vigente, 2 con stock menor que 10 |
| 1 | **entra a prueba** hoy en CORE_PROFIT (sección 6): MLM2727363007, la sin ventas de mayor contribución por unidad ($1,119). Hoy el presupuesto sin gastar paga una sola prueba |
| 30 | **en fila de prueba** (27 del grupo alto y 3 del medio): entran a medida que quede presupuesto sin gastar |
| 3 | fuera: anuncios borrados |

## 6. Cuándo se mueve cada publicación

1. **Entra a anuncios** si su publicación está activa, tiene stock ≥ 10, margen S4 vigente ≥ 25 % y al menos 1 venta en 90 días, y no tuvo una pausa observada en los últimos 90 días (las mismas condiciones que `incluir_publicacion`).
   - **Prueba para publicaciones sin ventas** (nuevas o viejas). Ninguna de las 31 de hoy tuvo una sola impresión de anuncio en 63 días: nunca tuvieron oportunidad. Entran sin el requisito de la venta, con las demás condiciones iguales, a la campaña que diga su margen. No hay campaña aparte.
   - **Tipos propios.** La prueba se abre con `iniciar_prueba` y se cierra con `terminar_prueba`, no con `incluir_publicacion` ni `pausar_fuga_30d`. Así cada una tiene su cupo, su cooldown y su historial, y descartar una no silencia la regla de fuga.
   - **Cuántas a la vez: las que paga el presupuesto que las ganadoras dejan sin gastar** (`prueba.out.txt`). Se abre una prueba nueva mientras el presupuesto diario de las campañas activas, menos su gasto promedio de 7 días, alcance para otra a $38 por día, el gasto mediano de un anuncio que corre (613 días observados). Medido: el gasto bajó de $877 el 2026-11-26 a $196 el 2026-12-02 porque las ganadoras se quedaron sin stock. Con el promedio de 7 días ($633 de $708) hoy cabe 1; con el último día ($512 sin gastar) cabrían 13. Por eso el número no es fijo: sube mientras falten las ganadoras y baja solo cuando vuelven. Se usa el promedio de 7 días porque Mercado Libre trata el presupuesto como promedio mensual: un día puede gastar más (el 2026-11-28 gastó $933). Tope adicional: 30 anuncios por campaña. Se abren como máximo 3 propuestas de prueba a la vez. Entran primero las de mayor contribución por unidad.
   - **Cómo se cuenta: por clics, no por días.** Desde que su `iniciar_prueba` se cierra como `aplicada_observada` (el anuncio corre, en cualquier campaña; si no es la pedida, el mismo ciclo propone moverlo y la prueba sigue contando), se suman los clics diarios del anuncio (`meli_ads_anuncio_obs`). Un clic solo existe si el anuncio corrió, así que no hace falta cruzar estados de anuncio y campaña, y una pausa por stock no corre el reloj.
   - **Si vende,** la prueba termina sola: ya cumple la regla normal y ya está en su campaña, sin moverla. Vender es cualquiera de tres señales: una orden en `ledger_event`, venta del anuncio en los datos diarios o en el agregado de 30 días del API. Esto incluye la venta indirecta (otro producto comprado tras el clic), como la de MLM2735443771, que tiene $2,489 por anuncios y 0 órdenes propias.
   - **Si no vende,** con 260 clics y ninguna de las tres señales, Orbit propone `terminar_prueba` (pausar el anuncio). Por la regla 6 de AGENTS.md, además pasaron al menos 10 días desde el inicio, el día en curso se descarta y el $0 se confirma contra el agregado de 30 días del API, como en `_pausar_fuga`. 260 clics es lo que necesita una publicación que convierte como la mediana de las que ya venden (1 venta cada 86 clics, 10 anuncios) para vender al menos una vez con 95 % de probabilidad. Comprobado contra la cuenta: contando clics desde el 2026-09-30, 9 de esos 10 anuncios hicieron su primera venta antes de 260 clics (el décimo, a los 410). La muestra es de 10 anuncios y los $38 por día incluyen a las ganadoras, así que una prueba nueva probablemente gaste menos y el cupo real sea mayor. A $2.95 por clic, una prueba cuesta como máximo unos $760.
   - **La regla de fuga no aplica a una publicación en prueba.** La fuga vigente pausa con 150 clics sin ventas, pero en la cuenta 2 de los 3 anuncios que llegaron a 150 clics sin vender vendieron después. Su salida es `terminar_prueba`.
   - **Una sola prueba por publicación.** La prueba son 260 clics acumulados, aunque se corten por falta de stock; al volver sigue contando. Una segunda prueba repetiría la misma medición, que ya dio 95 %. El historial sale de `meli_ads_propuesta` completo, sin el corte de 90 días.
2. **Grupo con histéresis:** sube a alto con margen ≥ 40 %, baja a medio con margen < 36 %, y entre ambos se queda donde está. Un anuncio `idle` no tiene grupo actual y entra al que diga su margen.
3. **Momento del movimiento:**
   - Un anuncio que no está corriendo (`paused`, `idle`, o de vuelta de `hold`) se mueve en cuanto es elegible.
   - Uno que está corriendo se mueve solo si la histéresis le cambió el grupo, y como máximo una vez cada 30 días. La fuente son los cierres `aplicada_observada` de la propia propuesta, que el ciclo ya lee 90 días hacia atrás (`DIAS_CIERRES_RECIENTES`).
4. **Sale de anuncios** por las reglas de MELI ADS 01: fuga sin ventas, o ACoS sobre margen. Con stock 0, Mercado Libre la pone en `hold` solo.
5. **Señal de estructura:** si el grupo alto pasa de 30 anuncios activos, el ciclo lo anota en sus motivos (sin aviso, como todo MELI ADS 01) para decidir si se parte por precio.

## 7. Forma técnica (para cuando se implemente)

Se compararon dos formas:

- **A (elegida): un mapa explícito en `config_version`**, por ejemplo `meli_campanas: {alto: {campaign_id, roas}, medio: {...}}` más los cortes (40/36 %). Se escribe por `config_write.proxima_config`. Una función pura `asignar(foto, mapa) -> tuple[Destino, ...]` decide grupo y destino en un módulo nuevo, `app/meli_ads/campanas.py`, con su propio candado de pureza. `politica.py` está en su tope de 1131 líneas: la inclusión se muda a `campanas.py`, que queda como único dueño de qué publicación entra a qué campaña, y el tope de `politica.py` baja.
- **B: inferir el destino en cada ciclo** a partir de las metas de las campañas activas. Es lo que hacía #838. Se descarta: el destino cambia si alguien toca una meta en el panel, y mezcla la estrategia con la foto del día.

Tipos previstos:
- `Grupo = Literal["alto", "medio"]`
- `Destino(item_id, grupo, campaign_id, motivo, accion: Literal["activar_aqui", "mover_y_activar", "se_queda", "esperar", "prueba", "fuera"])`

Lo que implica en MELI ADS 01:
- **Migración nueva.** El `CHECK` de `meli_ads_propuesta.tipo` admite 4 tipos. Hacen falta tres: `mover_campana` para mover un anuncio que corre en la campaña equivocada, con su cierre «aplicada» cuando el anuncio corre en la campaña pedida, e `iniciar_prueba` y `terminar_prueba` (sección 6). `incluir_publicacion` toma su destino del mapa.
- **Caducidad.** Una abierta cuyo destino ya no coincide con el mapa pasa a `obsoleta` y se reabre en el mismo ciclo con el correcto (la lógica de #838).
- **Validación y alcance.** Una publicación sin ventas en 90 días no pasa por `incluir_publicacion`: va por `iniciar_prueba`, con su propio cupo. `proxima_config` rechaza también un mismo `campaign_id` en dos grupos.
- **Lecturas.** Los clics de la prueba salen de `meli_ads_anuncio_obs` y el presupuesto de `meli_ads_campana_estado_obs`, que ya se leen. El historial de pruebas sale de `meli_ads_propuesta` completo. No hace falta leer precio, porque ya no se parte por precio. Las impresiones (`prints`) ya están en `meli_ads_anuncio_obs`.
- **Orbit propone; una persona mueve en el panel.** El endpoint para mover por API no está confirmado.

## 8. Matriz de fallos

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, respuesta vacía | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (función de entrada real) |
|---|---|---|---|---|---|
| Foto de Product Ads (anuncios y campañas) | Por publicación y por campaña, con la última corrida `ok` (vistas `*_estado_actual`) | La ingesta reintenta lo transitorio con `max(Retry-After, 2^k)` hasta 90 s. Ante 401/403 se detiene sin marcar nada. Una respuesta vacía o incompleta sella `ok=false` y la asignación sigue con la última corrida `ok` | Si un anuncio activo trae una campaña ausente del listado o sin estado, no se da por detenido: espera, sin moverlo. Un anuncio `idle` sí se asigna (Mercado Libre dice que no tiene campaña) | Sin corrida `ok` del día D-1, el ciclo no propone ni cierra nada. Un reinicio repite la misma asignación porque es pura | `ingestar_meli_ads` con 429, 401 y una respuesta vacía; `ejecutar_ciclo_meli_ads` con una campaña ausente (espera) y con un anuncio `idle` (se propone) |
| Mapa de campañas (`config_version`) | Por grupo | No aplica (lectura local). Si el mapa falta o no se puede leer, no hay propuestas de movimiento | Si un grupo apunta a una campaña que no está en la foto o está `paused`, no se proponen movimientos a ese grupo y queda el motivo `campana_destino_no_activa` | Un mapa nuevo vale desde el siguiente ciclo. Las abiertas con otro destino pasan a `obsoleta` y se reabren con el correcto | `proxima_config` rechaza un mapa sin `campaign_id` o con un grupo repetido; `ejecutar_ciclo_meli_ads` con un mapa que apunta a una campaña pausada |
| Margen S4 | Por publicación: última fila S4 y solo si está `disponible` (como `_SQL_MARGENES`) | No aplica (lectura local) | Margen de más de 48 h: el ciclo se abstiene y las abiertas no caducan | Histéresis 40/36 %: un margen que oscila no hace rebotar | `ejecutar_ciclo_meli_ads` con 39 → 41 → 39 → 35 % (se mueve una vez a alto y una a medio) y con margen viejo (no cierra) |
| Catálogo y stock | Por publicación | No aplica | Foto de más de 48 h: se abstiene | La vuelta de `hold` a stock es el momento de mover | `ejecutar_ciclo_meli_ads` con `hold` → activa y destino distinto |
| Ventas de 90 días (`ledger_event`) | Por publicación | No aplica | Ledger de más de 72 h: se abstiene, igual que `incluir_publicacion` hoy | — | `ejecutar_ciclo_meli_ads` con ledger viejo |
| Clics de la prueba (`meli_ads_anuncio_obs`), presupuesto sin gastar (`meli_ads_campana_estado_obs` y gasto diario) e historial de pruebas (`meli_ads_propuesta`) | Clics por anuncio, sumados desde el inicio de su prueba. Presupuesto por campaña activa, con el gasto promedio de 7 días, porque Mercado Libre trata el presupuesto como promedio mensual | La ingesta ya reintenta y sella `ok=false`. Un día sin corrida `ok` no suma clics: la prueba se alarga, nunca se acorta | Clics o gasto ilegibles, o ledger de más de 72 h: motivos `historial_no_disponible` y `ledger_no_disponible`, en `MOTIVOS_INDETERMINADOS`. No abre `iniciar_prueba` ni `terminar_prueba`, y no cierra las abiertas | La suma sale de los datos: un reinicio da el mismo resultado. Al pasar de `shadow` a `live` las abiertas pasan a `obsoleta`, como hoy, y se reabren en `live`; una prueba cuenta solo si su inicio se observó en el modo vigente | `ejecutar_ciclo_meli_ads` con: una sin ventas, $512 sin gastar y 5 abiertas de inclusión (sale `iniciar_prueba`); presupuesto sin gastar menor que el gasto de referencia (no sale, motivo `sin_presupuesto_libre`); sin días con impresiones en 60 días (no sale, motivo `gasto_referencia_no_disponible`); una venta indirecta de hace 45 días en una prueba con pausa por stock (no sale `terminar_prueba`); 260 clics sin ventas (sale `terminar_prueba`); 259 clics (no); 150 clics y $300 sin ventas en prueba (no sale `pausar_fuga_30d`); venta solo indirecta en el API (no, y la prueba termina por venta); un anuncio normal sin órdenes (no se toca); 120 clics, pausa por stock y 140 más (sale `terminar_prueba`); una publicación con prueba terminada (no se propone otra); `terminar_prueba` descartada (la fuga clásica sigue para anuncios normales); ledger viejo y clics ilegibles (ni abre ni cierra); y `cambia_modo_meli_ads` de `shadow` a `live` con una prueba abierta |
| Modo de MELI ADS 01 (`off`, `shadow`, `live`) | Global | — | — | En `off` no hay propuestas. Al pasar de `shadow` a `live`, las abiertas `shadow` pasan a `obsoleta`, como hoy | `cambia_modo_meli_ads` de `shadow` a `live` con un `mover_campana` abierto |
| Persona que mueve en el panel | Por propuesta | — | — | Se da por aplicada solo si el anuncio corre en la campaña pedida (`iniciar_prueba`: en cualquier campaña). Si se activó en otra campaña, la abierta pasa a `obsoleta` (`activada_en_otra_campana`) y el mismo ciclo abre `mover_campana` hacia la pedida. Una abierta no caduca por un dato ausente | `ejecutar_ciclo_meli_ads` con el anuncio activado en otra campaña (obsoleta más `mover_campana` en el mismo ciclo), en la pedida (aplicada), y un `iniciar_prueba` activado en otra campaña (aplicada, la prueba empieza, sale `mover_campana` y los clics siguen sumando) |

## 9. Lo que no está comprobado

- **La elasticidad `e`.** La estructura gana en todo el rango probado, con y sin tope. Las metas sí dependen de `e`, pero mientras el presupuesto tope conviene la meta baja que gaste todo.
- **La venta indirecta.** El ACoS de Mercado Libre la incluye. Con solo venta directa, la ganancia por peso baja (CORE 1.03, SCALE 0.57), pero el orden entre campañas no cambia.
- **Si mover reinicia el aprendizaje** en Mercado Libre.
- **Si existe un endpoint vigente para mover por API.**
- **Cuánto presupuesto reciben las de prueba.** Comparten campaña con las que venden, y esas campañas gastan todo su presupuesto. Mercado Libre puede darles pocas impresiones mientras no tengan historia. Se mide con las impresiones (`prints`) de las primeras pruebas: si casi no reciben, la alternativa es darles presupuesto propio reutilizando SCALE_ML, que de todos modos queda libre.
- **`lost_impression_share_by_budget` no se lee hoy.** Leerlo mediría directo cuándo falta presupuesto.

## 10. Decisiones de David

Aprobado el 2026-12-02 («ok sigue pero no implementes todavía»): la dirección del plan (agrupar por margen en lugar de una sola campaña) y pedir la revisión de otro modelo antes de escribir código.

**Confirmado por David el 2026-12-03** («ok confirmo las dos»):

1. **Dos campañas en lugar de tres.** La v1 partía el grupo alto por precio; eso no aporta y divide el presupuesto.
2. **CORE_PROFIT es el grupo alto y conserva su meta de 22.2 %.** NEW_LAUNCH se reactiva para el grupo medio (ACoS 16.7 %), y SCALE_ML se pausa cuando sus anuncios pasen a CORE_PROFIT.

**Publicaciones sin ventas** (David, 2026-12-03): primero «la de prueba no por ahora», sin campaña aparte; después «las publicaciones sin ventas también se deben poder impulsar». El plan las impulsa dentro de las dos campañas confirmadas, con la prueba de la sección 6. David pidió que los números salieran de sus datos en lugar de confirmarlos él («tú confirma con datos»). Quedan medidos en `prueba.py`: cuántas a la vez según el presupuesto sin gastar, 260 clics por prueba y una prueba por publicación (sección 6).

Sigue sin implementarse. Nada se toca en Mercado Libre ni en el código de Orbit hasta que David lo pida.

Aparte de anuncios: 10 de las 12 ganadoras están sin stock. Es el freno mayor de la venta por anuncios.
