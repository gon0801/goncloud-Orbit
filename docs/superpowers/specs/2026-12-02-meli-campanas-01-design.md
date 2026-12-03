# MELI CAMPAÑAS 01: qué campañas de Mercado Libre tener activas y a cuál va cada publicación

Estado: **diseño y prototipo, sin código de Orbit** (v2). Revisión independiente de Gemini 4 Neon: ronda 1 con cambios requeridos; ronda 2 **APROBADO**, sin P0/P1, y sus 2 notas P2 incorporadas. Ronda 3, solo sobre la ventana de lanzamiento: 3 P1 (salida sin fuente de edad, cupo de inclusión que nunca le tocaba, lectura fallida que cerraba abiertas) y 1 P2; corregidos rediseñando la ventana sobre `date_created`. Fue la última ronda permitida: esas correcciones no tienen veredicto de Neon.
Datos: lecturas de producción con `orbit_read`, 63 días cerrados (del 2026-09-30 al 2026-12-01).

Prototipo reproducible en `docs/evidencia/meli-campanas-01/`:
1. `extraer.sh` regenera los CSV en solo lectura. Esos CSV no se versionan: son datos de producción por publicación.
2. `prototipo.py` imprime cada hecho y cada porcentaje que cita este plan.
3. `asignacion.py` asigna cada publicación a su campaña.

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
| Margen alto | CORE_PROFIT_ARRAS (su meta actual) | margen ≥ 40 % | 4.5 (22.2 %) | 24 (15 con ventas y 9 en lanzamiento) |
| Margen medio | NEW_LAUNCH_ARRAS (se reactiva) | margen de 25 a 36 % | 6.0 (16.7 %) | 5 |

- **SCALE_ML_ARRAS se pausa** cuando sus anuncios pasen a CORE_PROFIT. Sus 3 ganadoras están en `hold` y se mueven al volver a tener stock.
- **Hot Sale** queda pausada para fechas especiales.
- **Por qué CORE_PROFIT para el grupo alto:** su meta de 22.2 % sobre productos de margen alto es la que más ganancia dejó por peso (1.56 contra 0.80). Con el presupuesto topado, el modelo pide metas de 12 a 17 % para el grupo medio y de 17 a 27 % para el alto.
- **Las metas solo suben si una campaña deja de gastar todo su presupuesto.** La palanca es el presupuesto. La regla `subir_presupuesto` de MELI ADS 01 ya lo sube un 20 % cuando la campaña topa con un ACoS bajo su margen.
- **Presupuesto inicial:** los $708 diarios de hoy, unos $600 al grupo alto y $100 al medio.

Asignación de hoy (`asignacion.out.txt`):

| Publicaciones | Qué pasa |
|---|---|
| 15 | al grupo alto: 14 «mover y activar» (8 vienen de NEW_LAUNCH, 4 sin campaña, 2 de SCALE_ML) y 1 «se queda» (MLM2735443771, que ya corre en CORE_PROFIT) |
| 9 | al grupo alto **en lanzamiento**: publicadas el 2026-11-24, sin campaña, margen 42–51 %, todavía sin ventas. Entran por la ventana de lanzamiento (sección 6) |
| 5 | al grupo medio (3 «activar aquí», 2 «mover y activar») |
| 25 | esperan: 17 publicaciones pausadas o sin stock, 6 sin margen S4 vigente, 2 con stock menor que 10 |
| 22 | tienen stock y margen y existen desde antes del 2026-10-16, pero no registran **ninguna venta en 90 días** (unas 11 visitas al mes en promedio). La regla vigente de MELI ADS 01 no las propone. David decidió no probarlas por ahora (sección 10) |
| 3 | fuera: anuncios borrados |

## 6. Cuándo se mueve cada publicación

1. **Entra a anuncios** si su publicación está activa, tiene stock ≥ 10, margen S4 vigente ≥ 25 % y al menos 1 venta en 90 días, y no tuvo una pausa observada en los últimos 90 días (las mismas condiciones que `incluir_publicacion`).
   - **Ventana de lanzamiento.** Una publicación nueva no puede tener ventas previas. Mientras tenga 60 días o menos de publicada, entra sin el requisito de la venta, con las demás condiciones iguales, a la campaña que diga su margen. La edad sale de `date_created` de Mercado Libre, que la ingesta de catálogo ya recibe en `/items/{id}` (`app/meli/catalogo.py:189`) y hoy descarta. Un solo umbral para abrir y para seguir abierta: una propuesta de lanzamiento caduca como `obsoleta` al pasar de 60 días sin aplicarse.
   - **Cupo propio.** El cupo de `incluir_publicacion` (5 abiertas) se ordena por `contribución × órdenes de 90 días`, que vale 0 en una publicación nueva: nunca entraría. Las de lanzamiento tienen su propio cupo de 3 abiertas, ordenadas por menos días restantes de ventana, sin quitarle lugar a las que ya venden.
   - **Salida.** Si con 90 días de publicada sigue con 0 ventas en 90 días (todos los canales, `ledger_event`) y su anuncio corre, Orbit propone pausarla por `pausar_fuga_30d` con esa segunda condición, sin tipo nuevo. La condición se abre solo entre los 90 y los 120 días de edad, así que no toca anuncios viejos. Si la publicación entró antes del día 60, corrió al menos 30 días. La pausa cuenta para el anti-ping-pong de 90 días, y para entonces la ventana ya cerró: no se repite.
2. **Grupo con histéresis:** sube a alto con margen ≥ 40 %, baja a medio con margen < 36 %, y entre ambos se queda donde está. Un anuncio `idle` no tiene grupo actual y entra al que diga su margen.
3. **Momento del movimiento:**
   - Un anuncio que no está corriendo (`paused`, `idle`, o de vuelta de `hold`) se mueve en cuanto es elegible.
   - Uno que está corriendo se mueve solo si la histéresis le cambió el grupo, y como máximo una vez cada 30 días. La fuente son los cierres `aplicada_observada` de la propia propuesta, que el ciclo ya lee 90 días hacia atrás (`DIAS_CIERRES_RECIENTES`).
4. **Sale de anuncios** por las reglas de MELI ADS 01: fuga sin ventas, o ACoS sobre margen. Con stock 0, Mercado Libre la pone en `hold` solo.
5. **Señal de estructura:** si el grupo alto pasa de 30 anuncios activos, el ciclo lo anota en sus motivos (sin aviso, como todo MELI ADS 01) para decidir si se parte por precio.

## 7. Forma técnica (para cuando se implemente)

Se compararon dos formas:

- **A (elegida): un mapa explícito en `config_version`**, por ejemplo `meli_campanas: {alto: {campaign_id, roas}, medio: {...}}` más los cortes (40/36 %). Se escribe por `config_write.proxima_config`. Una función pura `asignar(foto, mapa) -> tuple[Destino, ...]` decide grupo y destino, bajo el mismo candado de pureza que `politica.py`.
- **B: inferir el destino en cada ciclo** a partir de las metas de las campañas activas. Es lo que hacía #838. Se descarta: el destino cambia si alguien toca una meta en el panel, y mezcla la estrategia con la foto del día.

Tipos previstos:
- `Grupo = Literal["alto", "medio"]`
- `Destino(item_id, grupo, campaign_id, motivo, accion: Literal["activar_aqui", "mover_y_activar", "se_queda", "esperar", "sin_ventas", "fuera"])`

Lo que implica en MELI ADS 01:
- **Migración nueva.** El `CHECK` de `meli_ads_propuesta.tipo` admite 4 tipos. Hace falta `mover_campana` para mover un anuncio que corre en la campaña equivocada, con su cierre «aplicada» cuando el anuncio corre en la campaña pedida. `incluir_publicacion` toma su destino del mapa.
- **Caducidad.** Una abierta cuyo destino ya no coincide con el mapa pasa a `obsoleta` y se reabre en el mismo ciclo con el correcto (la lógica de #838).
- **Validación y alcance.** El requisito de al menos 1 venta en 90 días aplica solo a `incluir_publicacion`: no saca a un anuncio que ya corre. `proxima_config` rechaza también un mismo `campaign_id` en dos grupos.
- **Lecturas.** La edad de la publicación necesita guardar `date_created` en la observación de catálogo: una columna nueva en la misma migración. El prototipo usa la primera observación (`altas.csv`) porque esa columna todavía no existe. No hace falta leer precio, porque ya no se parte por precio. Las impresiones (`prints`) ya están en `meli_ads_anuncio_obs`.
- **Orbit propone; una persona mueve en el panel.** El endpoint para mover por API no está confirmado.

## 8. Matriz de fallos

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, respuesta vacía | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (función de entrada real) |
|---|---|---|---|---|---|
| Foto de Product Ads (anuncios y campañas) | Por publicación y por campaña, con la última corrida `ok` (vistas `*_estado_actual`) | La ingesta reintenta lo transitorio con `max(Retry-After, 2^k)` hasta 90 s. Ante 401/403 se detiene sin marcar nada. Una respuesta vacía o incompleta sella `ok=false` y la asignación sigue con la última corrida `ok` | Si un anuncio activo trae una campaña ausente del listado o sin estado, no se da por detenido: espera, sin moverlo. Un anuncio `idle` sí se asigna (Mercado Libre dice que no tiene campaña) | Sin corrida `ok` del día D-1, el ciclo no propone ni cierra nada. Un reinicio repite la misma asignación porque es pura | `ingestar_meli_ads` con 429, 401 y una respuesta vacía; `ejecutar_ciclo_meli_ads` con una campaña ausente (espera) y con un anuncio `idle` (se propone) |
| Mapa de campañas (`config_version`) | Por grupo | No aplica (lectura local). Si el mapa falta o no se puede leer, no hay propuestas de movimiento | Si un grupo apunta a una campaña que no está en la foto o está `paused`, no se proponen movimientos a ese grupo y queda el motivo `campana_destino_no_activa` | Un mapa nuevo vale desde el siguiente ciclo. Las abiertas con otro destino pasan a `obsoleta` y se reabren con el correcto | `proxima_config` rechaza un mapa sin `campaign_id` o con un grupo repetido; `ejecutar_ciclo_meli_ads` con un mapa que apunta a una campaña pausada |
| Margen S4 | Por publicación: última fila S4 y solo si está `disponible` (como `_SQL_MARGENES`) | No aplica (lectura local) | Margen de más de 48 h: el ciclo se abstiene y las abiertas no caducan | Histéresis 40/36 %: un margen que oscila no hace rebotar | `ejecutar_ciclo_meli_ads` con 39 → 41 → 39 → 35 % (se mueve una vez a alto y una a medio) y con margen viejo (no cierra) |
| Catálogo y stock | Por publicación | No aplica | Foto de más de 48 h: se abstiene | La vuelta de `hold` a stock es el momento de mover | `ejecutar_ciclo_meli_ads` con `hold` → activa y destino distinto |
| Ventas de 90 días (`ledger_event`) | Por publicación | No aplica | Ledger de más de 72 h: se abstiene, igual que `incluir_publicacion` hoy | — | `ejecutar_ciclo_meli_ads` con ledger viejo |
| Edad de la publicación (`date_created`) | Por publicación, en días desde su alta en Mercado Libre | La ingesta de catálogo ya reintenta y sella `ok=false` como hoy. Si `/items/{id}` no trae `date_created`, la columna queda vacía | Sin fecha de alta o con catálogo de más de 48 h: motivo `antiguedad_no_disponible`, agregado a `MOTIVOS_INDETERMINADOS`. No abre propuestas de lanzamiento ni de salida, y no cierra las abiertas | La edad se mide desde la fecha de alta: un reinicio, un día sin ingesta o un cambio de modo no la alargan. Al pasar de `shadow` a `live` las abiertas pasan a `obsoleta`, como hoy, y se reabren en `live` mientras la publicación tenga 60 días o menos. Una republicación con otro `item_id` es nueva para Mercado Libre y también aquí | `ejecutar_ciclo_meli_ads` con: una de 9 días sin ventas (se propone en el cupo de lanzamiento aunque haya 5 abiertas de inclusión); una de 61 días (no se propone y la abierta caduca); una sin `date_created` (ni abre ni cierra); una de 95 días que corre con 0 ventas (se propone pausar); una de 400 días con 0 ventas (no se toca); y `cambia_modo_meli_ads` de `shadow` a `live` con una de lanzamiento abierta |
| Modo de MELI ADS 01 (`off`, `shadow`, `live`) | Global | — | — | En `off` no hay propuestas. Al pasar de `shadow` a `live`, las abiertas `shadow` pasan a `obsoleta`, como hoy | `cambia_modo_meli_ads` de `shadow` a `live` con un `mover_campana` abierto |
| Persona que mueve en el panel | Por propuesta | — | — | Se da por aplicada solo si el anuncio corre en la campaña pedida. Una abierta no caduca por un dato ausente | `ejecutar_ciclo_meli_ads` con el anuncio activado en otra campaña (sigue abierta) y en la pedida (aplicada) |

## 9. Lo que no está comprobado

- **La elasticidad `e`.** La estructura gana en todo el rango probado, con y sin tope. Las metas sí dependen de `e`, pero mientras el presupuesto tope conviene la meta baja que gaste todo.
- **La venta indirecta.** El ACoS de Mercado Libre la incluye. Con solo venta directa, la ganancia por peso baja (CORE 1.03, SCALE 0.57), pero el orden entre campañas no cambia.
- **Si mover reinicia el aprendizaje** en Mercado Libre.
- **Si existe un endpoint vigente para mover por API.**
- **Cuánto presupuesto reciben las de lanzamiento.** Entran a CORE_PROFIT, que topa su presupuesto, junto a las que ya venden. Mercado Libre reparte ese presupuesto y puede darles poco mientras no tengan historia. El gasto sin ventas queda dentro del presupuesto de la campaña y termina con la propuesta de pausa a los 90 días de publicada.
- **Que `/items/{id}` traiga `date_created`.** Es un campo estándar de la publicación, pero Orbit hoy no lo guarda. Si faltara, no hay ventana y la publicación espera a su primera venta, como hoy.
- **`lost_impression_share_by_budget` no se lee hoy.** Leerlo mediría directo cuándo falta presupuesto.

## 10. Decisiones de David

Aprobado el 2026-12-02 («ok sigue pero no implementes todavía»): la dirección del plan (agrupar por margen en lugar de una sola campaña) y pedir la revisión de otro modelo antes de escribir código.

**Confirmado por David el 2026-12-03** («ok confirmo las dos»):

1. **Dos campañas en lugar de tres.** La v1 partía el grupo alto por precio; eso no aporta y divide el presupuesto.
2. **CORE_PROFIT es el grupo alto y conserva su meta de 22.2 %.** NEW_LAUNCH se reactiva para el grupo medio (ACoS 16.7 %), y SCALE_ML se pausa cuando sus anuncios pasen a CORE_PROFIT.

**Campaña de prueba para las que no venden: no, por ahora** (David, 2026-12-03). Las 22 publicaciones viejas sin ventas en 90 días se quedan fuera de anuncios.

**Propuesta pendiente de confirmar:** la ventana de lanzamiento de 60 días (sección 6), que responde a la pregunta de David de cómo se impulsa una publicación nueva. Sin ella, la regla vigente nunca la anunciaría. Hoy entrarían 9 publicaciones del 2026-11-24.

Sigue sin implementarse. Nada se toca en Mercado Libre ni en el código de Orbit hasta que David lo pida.

Aparte de anuncios: 10 de las 12 ganadoras están sin stock. Es el freno mayor de la venta por anuncios.
