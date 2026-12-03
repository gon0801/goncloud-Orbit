# MELI CAMPAÑAS 01: qué campañas de Mercado Libre tener activas y a cuál va cada publicación

Estado: **diseño y prototipo, sin código de Orbit**. Fecha de los datos: 2026-12-02 (lecturas de producción con `orbit_read`).
Prototipo reproducible en `docs/evidencia/meli-campanas-01/`. `extraer.sh` regenera los CSV de solo lectura; esos CSV no se versionan porque son datos de producción por publicación. Después se corren `prototipo.py` y `asignacion.py`; sus salidas del 2026-12-02 están en los `.out.txt`.

## 1. Qué decide este plan

1. Cuántas campañas de Product Ads conviene tener activas y con qué ROAS objetivo (`ACoS = 100 / ROAS`).
2. A qué campaña va cada publicación y en qué momento se mueve.
3. Si conviene una sola campaña.

El PR #838 (revertido en #840) elegía una campaña destino entre las que ya existían, sin un plan de campañas detrás. Este diseño fija primero la estructura. La regla de destino que use Orbit después saldrá de aquí.

## 2. Hechos medidos (63 días cerrados, 2026-09-30 a 2026-12-01)

| Hecho | Dato | Fuente |
|---|---|---|
| Peso de los anuncios en la venta | $184,928 de $232,733 (79 %) vinieron por anuncios | `v_meli_ads_anuncio_latest` contra `ledger_event` |
| Publicaciones que gastaron | 12 de 79 | `v_meli_ads_anuncio_latest` |
| Ganadoras hoy | 9 de esas 12 están en `hold` por stock 0; la semana del 30-nov solo 4 gastaron ($940) | `meli_publicacion_observation`, serie semanal |
| Presupuesto | CORE_PROFIT gastó $240.6/día con presupuesto de $240; SCALE_ML $445/día de $468 (95 %) | `v_meli_ads_campana_latest` |
| ACoS logrado | CORE_PROFIT 17.7 % (meta 22.2 %); SCALE_ML 28.2 % (meta 28.6 %) | ídem |
| Campañas inactivas | NEW_LAUNCH_ARRAS: 37 anuncios, $0 en 63 días. Hot Sale: 0 anuncios. Campaña 301621274: 24 anuncios `idle`, fuera del listado | `v_meli_ads_campana_estado_actual`, `v_meli_ads_anuncio_estado_actual` |
| Catálogo sin anunciar | 51 publicaciones con stock ≥ 10 y margen S4; solo 2 corren anuncios hoy | `items.csv` (de `extraer.sh`) |
| Margen de las 51 | dos grupos claros: 8 entre 28 y 33 %, 43 entre 42 y 59 %; nada entre 33 y 42 % | `prototipo.out.txt` |
| Precio del grupo alto | 19 entre $745 y $1,189; 24 entre $1,488 y $1,989 | `precios.csv` (de `extraer.sh`) |

Lectura: hoy el gasto está frenado por presupuesto y por stock, no por la estructura. Aun así, la estructura decide adónde va cada peso cuando haya stock y presupuesto. Hoy está desordenada: CORE_PROFIT, con meta de ACoS baja, tiene sobre todo productos de margen 47 a 55 %. NEW_LAUNCH está pausada con 37 anuncios. Y 24 anuncios no están en ninguna campaña.

## 3. Reglas de Mercado Libre que condicionan el diseño

Leídas en las páginas oficiales; las URL y las copias están en el informe de la investigación (scratchpad de la sesión del 2026-12-02).

- Una publicación está en **una sola campaña** a la vez. Se mueve en el panel con «Mover a una campaña» (sellers.mercadolibre.com, learning-center «how to create advertising campaigns»).
- El ACoS objetivo se reemplazó por **ROAS objetivo** (1x a 35x); `acos_target` solo se publicó hasta el 30-mar-2026. Mercado Libre puja solo según el ROAS y la relevancia; el vendedor no fija la puja.
- El presupuesto es el **promedio diario de un presupuesto mensual**: lo que no se gasta un día se usa los días siguientes del mes. La API expone `lost_impression_share_by_budget`, la parte de impresiones perdidas por falta de presupuesto.
- Recomendación oficial: campañas manuales de **15 a 30 anuncios de precio y margen parecidos**, y mantener una campaña unos **30 días** para que se estabilice.
- La campaña automática maneja el ROAS por su cuenta.
- **No confirmado:** si mover una publicación reinicia su aprendizaje, y si existe un endpoint vigente para moverla por API. Los GET heredados de `/advertising/product_ads/items` dan 404 desde el 27-may-2026.

## 4. Opciones comparadas

Modelo del prototipo (`prototipo.py`): la venta por anuncios de cada publicación crece con el ACoS objetivo según una elasticidad `e`, y la ganancia es `venta × (margen − ACoS)`. De ahí sale que el ACoS óptimo de cada publicación es `margen × e / (1 + e)`, **proporcional a su margen**. Agrupar por margen es la forma natural. Lo que falta decidir es cuántos grupos y cuánto se pierde por redondear.

`e` no se conoce. Por eso el prototipo prueba de 0.3 a 2.5 y mide qué parte de la ganancia ideal logra cada estructura (ideal = una campaña por publicación):

| e (ACoS óptimo típico) | 1 campaña | 2 por margen | 3 por margen | 1 sola, sin los de margen < 40 % |
|---|---|---|---|---|
| 0.6 (19 %) | 98.2 % | 99.7 % | 99.9 % | 87.1 % |
| 1.0 (25 %) | 96.5 % | 99.3 % | 99.8 % | 88.7 % |
| 1.5 (30 %) | 93.8 % | 98.6 % | 99.6 % | 90.1 % |
| 2.5 (36 %) | 87.0 % | 96.8 % | 99.1 % | — |

En todos los casos el corte óptimo de 2 grupos cae en 33 %, justo en el hueco entre los dos grupos de margen.

- **Una sola campaña:** pierde de 2 a 13 % de la ganancia alcanzable, y más cuanto más responde la venta al ACoS. O le da demasiado ACoS a los productos de 28 a 33 %, o muy poco a los de 50 %. **Se descarta.**
- **Sacar de anuncios los de margen bajo:** pierde de 10 a 13 %. Los 8 productos de 28 a 33 % sí dejan ganancia con un ACoS cercano a 18 %; el set con cofre (MLM3249053848) vendió $20,471 con ACoS de 17 %. **Se descarta.**
- **2 grupos por margen:** captura de 96.8 a 99.7 %.
- **Un tercer grupo de margen:** suma como mucho 2 puntos. Lo que sí pesa es la recomendación de Mercado Libre de 15 a 30 anuncios por campaña con precio parecido: el grupo alto tiene 43 publicaciones y dos rangos de precio separados. Partirlo por precio no cambia el ROAS (ambas mitades llevan el mismo); solo separa presupuestos, para que los sets premium no se coman a los «solo arras» de $745 a $1,189, ni al revés.
- **Campaña automática de Mercado Libre:** maneja el ROAS por su cuenta y no puede saber nuestro margen. **Se descarta** para el catálogo principal.

## 5. Recomendación

Tres campañas activas. Se reutilizan las que ya existen para no perder su historia:

| Campaña | Reutiliza | Quién entra | ROAS objetivo (ACoS) | Publicaciones elegibles hoy |
|---|---|---|---|---|
| Margen alto premium | SCALE_ML_ARRAS | margen ≥ 40 % y precio ≥ $1,200 | 3.5 (28.6 %), igual que hoy | 24 |
| Margen alto accesible | NEW_LAUNCH_ARRAS (hoy pausada, se reactiva y se renombra) | margen ≥ 40 % y precio < $1,200 | 3.5 (28.6 %) | 19 |
| Margen medio | CORE_PROFIT_ARRAS | margen de 25 a 36 % | 5.5 (18 %); hoy 4.5 (22.2 %) | 8 |

Hot Sale queda pausada para fechas especiales. La campaña 301621274 no existe en el listado: sus anuncios se reparten entre las tres.

Por qué estos ROAS: con `e` entre 1 y 1.5, el óptimo del grupo alto cae entre 25 y 30 % de ACoS, y la meta actual de 28.6 % ya está ahí. El grupo medio cae entre 15.5 y 19 %; su meta actual de 22.2 % le da a esos productos más ACoS del que pueden pagar.

Presupuesto inicial: el mismo total de hoy ($708 al día) repartido por gasto esperado. A partir de ahí lo ajusta la regla `subir_presupuesto` que ya existe en MELI ADS 01: campaña que topa su presupuesto con un ACoS bajo su margen.

Resultado del prototipo de asignación (`asignacion.out.txt`):
- 24 al grupo premium, 19 al accesible y 8 al medio.
- 25 esperan: 19 por falta de stock y 6 sin margen S4.
- 3 quedan fuera (anuncios borrados).
- Acciones: 37 «mover y activar», 12 «activar aquí» y 2 «se queda». De los 37 movimientos, 21 son anuncios que hoy no tienen campaña.

## 6. Cuándo se mueve cada publicación

1. **Entra a anuncios** cuando su publicación está activa, tiene stock ≥ 10, margen S4 vigente ≥ 25 % y no tuvo una pausa observada por fuga o margen en los últimos 90 días.
2. **Grupo con histéresis:** pasa a alto con margen ≥ 40 % y baja a medio con margen < 36 %. Entre 36 y 40 % se queda donde está, para que un cambio de precio o de comisión no la haga rebotar. Dentro del grupo alto, el precio decide premium o accesible, con el corte en $1,200.
3. **Momento del movimiento:** solo en tres eventos.
   - Al activarse por primera vez.
   - Al volver de `hold` a stock. Ese día ya no está corriendo, así que no se pierde nada.
   - Cuando la histéresis la cambia de grupo. En ese caso, como máximo una vez cada 30 días por publicación, por el aprendizaje de 30 días que recomienda Mercado Libre.
4. **Sale de anuncios** si su margen baja de 25 %, o por las reglas de MELI ADS 01: fuga sin ventas, o ACoS sobre margen. Con stock 0, Mercado Libre la pone en `hold` solo; Orbit no hace nada.
5. **Señal para revisar la estructura:** si una campaña pasa de 30 anuncios activos, o si en 14 días una publicación activa recibe menos de 10 % de las impresiones de la mediana de su campaña, Orbit lo propone para revisar. No crea campañas por su cuenta.

## 7. Forma técnica (para cuando se implemente)

Se compararon dos formas:

- **A (elegida): un mapa explícito de campañas en `config_version`.** Por ejemplo `meli_campanas: {alto_premium: {campaign_id, roas}, alto_accesible: {...}, medio: {...}}`, más los cortes (40/36 %, $1,200, stock 10). Una función pura `asignar(foto, mapa) -> tuple[Destino, ...]` decide grupo y destino. La regla `incluir_publicacion` de MELI ADS 01 usa ese destino en vez de adivinarlo. El estado tiene un solo dueño (el mapa) y la política no infiere nada de los nombres ni de las metas de las campañas.
- **B: inferir el destino en cada ciclo** a partir del ACoS objetivo de las campañas activas. Es lo que hacía #838. **Se descarta:** el destino cambia si alguien toca una meta en el panel, depende de que el dato de meta exista, y mezcla la estrategia con la foto del día.

Tipos previstos:
- `Grupo = Literal["alto_premium", "alto_accesible", "medio"]`
- `Destino(item_id, grupo, campaign_id, motivo, accion: Literal["activar_aqui", "mover_y_activar", "se_queda", "esperar", "fuera"])`
- La función `asignar` es pura (mismo candado de pureza que `politica.py`).

Orbit **propone; no escribe en Mercado Libre**. El endpoint para mover por API no está confirmado, así que el movimiento lo hace una persona en el panel y Orbit observa el efecto, como ya hace MELI ADS 01.

## 8. Matriz de fallos

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, respuesta vacía | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba que lo demuestra |
|---|---|---|---|---|---|
| Foto de Product Ads (anuncios y campañas) | Por publicación y por campaña, con la última corrida `ok` | Lo maneja la ingesta de MELI ADS 01: reintenta lo transitorio, se detiene ante 401/403 y una respuesta vacía no sobrescribe | Si falta la campaña de un anuncio o su estado, no se da por detenida (regla 3): se espera | Lee solo la última corrida `ok`; un reinicio repite la misma asignación porque es pura | Prueba de `asignar` con campaña ausente o sin estado: «esperar», nunca «mover» |
| Mapa de campañas en `config_version` | Por grupo | — | Mapa ausente o con un `campaign_id` que no está en la foto: no propone movimientos y avisa una vez | El cambio de mapa se aplica en el siguiente ciclo, sin reabrir lo ya aplicado | Prueba con mapa incompleto y con campaña inexistente |
| Margen S4 | Por publicación (última fila S4 por miembro) | — | Si tiene más de 48 h, se abstiene y no mueve | La histéresis evita rebotes con márgenes que oscilan | Prueba de histéresis 39 → 41 → 39 → 35 |
| Catálogo y stock | Por publicación | — | Si tiene más de 48 h, se abstiene | La vuelta de `hold` es el momento de mover | Prueba de `hold` → activa con destino distinto |
| Persona que mueve en el panel | Por propuesta | — | — | Se da por aplicada solo si el anuncio corre en la campaña pedida | Prueba de cierre por efecto observado |

## 9. Lo que no está comprobado

- **La elasticidad `e`.** La estructura no depende de ella: 2 o 3 grupos ganan en todo el rango. Los ROAS sí. El de medio se ajusta con la medición de 14 días que ya existe (antes y después). No hace falta esperar para decidir la estructura.
- Si mover una publicación reinicia su aprendizaje en Mercado Libre. Por eso solo se mueve en los tres eventos del punto 6.
- Si existe un endpoint vigente para mover por API. Por eso Orbit solo propone.
- `lost_impression_share_by_budget` no se lee hoy. Leerlo mediría directo cuándo falta presupuesto, en vez de inferirlo de «gastó todo».

## 10. Decisiones de David (2026-12-02)

David aprobó con «ok sigue pero no implementes todavía»:

1. Tres campañas (alto premium, alto accesible, medio) en lugar de una sola.
2. Bajar la meta de CORE_PROFIT de ROAS 4.5 a 5.5 (de 22.2 % a 18 % de ACoS) y moverle los productos de margen alto.
3. Reactivar NEW_LAUNCH_ARRAS como «margen alto accesible».
4. Subir este plan y pedir la revisión de otro modelo antes de escribir código.

Sigue sin implementarse. No se toca Mercado Libre ni el código de Orbit hasta que David lo pida. Que Orbit proponga los movimientos y una persona los haga en el panel es parte del diseño (sección 7).

Aparte de anuncios: 9 de las 12 ganadoras están sin stock. Ese es hoy el freno mayor de la venta por anuncios.
