# MeLi Ads: lectura que se recupera y stock por juego

Pedido de David (2026-12-28): «sí, haz los fixes», tras revisar las oportunidades de Mercado Libre.
Base: `origin/master` `83309e8f`. Sin migración, sin escrituras en Mercado Libre.

## Qué pasa hoy (medido en producción)

- `meli_ads_detalle` falla desde el 2026-12-24 con «no concilia el cost». Los días culpables fueron el 21-dic (24, 25, 26 y 28-dic) y el 22-dic (27-dic): días viejos de la ventana de 7, ya guardados y conciliados en la corrida del 23-dic. La diferencia fue de $0.83 a $5.74.
- El 2026-12-29 a las 02:20 UTC los 7 días (21 al 27-dic) conciliaban al centavo. El descuadre viene del API a la hora del cron (13:35 UTC) y no es un cambio de contrato.
- `ingestar_meli_ads` aborta toda la corrida por un solo día. Sin corrida `ok` el ciclo se abstiene y `/cortes` queda congelado.
- `meli_publicacion_observation.stock` suma las variantes. MLM2737034243 tiene 7 variantes con 6 piezas cada una y aparece con 42. Las variantes comparten caja, charola o cofre, así que vender una baja a las demás.

## Cambios

1. **Cuarentena por día** (`app/meli_ads/ingesta.py`). Si un día anterior al corte no concilia, no se escribe ninguna fila de ese día y la corrida sigue. Se conserva lo ya guardado. El motivo queda en `skip_reason` y en la salida del comando. El día de corte sigue siendo obligatorio: si no concilia, la corrida falla completa como hoy.
2. **Dos reintentos diarios** (`tools/despliegue/crontab-orbit.txt`). La línea `meli-ads:detalle` pasa de `35 13 * * *` a `35 13,17,21 * * *`. La ingesta deduplica por huella y el índice único de propuestas abiertas impide duplicados.
3. **Stock para anuncios** (`app/meli_ads/ciclo.py`). El ciclo usa el MÁXIMO de las variantes, no la suma. Es la cantidad que con seguridad se puede vender, compartan o no componentes. No cambia la columna `stock` del catálogo, que leen otras pantallas. El umbral de 10 no cambia.

Alternativas descartadas: subir la tolerancia de $0.02 (daría por buena una foto incoherente) y leer los componentes de Odoo (otra dependencia para una compuerta de 10 piezas).

## Matriz de fallos

| Frontera | (1) Nivel | (2) Timeout, 429/500, 401/403, vacío | (3) Pieza vecina caída | (4) Modo, cierre del día, reinicio | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Product Ads, día viejo | Por día: suma de anuncios contra suma de campañas | Sin cambio: reintento de lo transitorio; 401/403, vacío o paginación rota abortan todo. Solo el descuadre se pone en cuarentena | Sin fila previa el día queda ausente (`None`), nunca en cero | La siguiente corrida relee la ventana de 7 días | `ingestar_meli_ads`: día viejo descuadrado da `ok=true`, conserva la fila previa y guarda los demás días |
| Product Ads, día de corte | Por día | Descuadre: falla y no escribe nada | El ciclo se abstiene | Reintento a las 17:35 y 21:35 UTC, antes del cambio de día en México (06:00 UTC) | `ingestar_meli_ads`: corte descuadrado da `ok=false` y cero filas |
| Ciclo repetido el mismo día | Por fecha de corte | No aplica | Sin ingesta `ok` se abstiene | Una abierta no se duplica; el candado de modo sigue | `ejecutar_ciclo_meli_ads` dos veces con la misma foto: mismas abiertas |
| Catálogo: variantes | Por publicación | Una variante sin stock legible da `None`, igual que hoy | Fila sin `variantes` usa la columna `stock` | Una abierta con stock real menor que 10 pasa a obsoleta por la regla vigente | `ejecutar_ciclo_meli_ads`: 7 variantes de 6 da `stock_bajo`; una variante de 16 sí se propone |
| Cron | Una línea | `cron-avisa` avisa el fallo técnico | `flock` evita dos corridas a la vez | `cron_orbit.sh` respalda y restaura el bloque | Prueba de contrato de la línea |

## Entrega

Un PR de código con las pruebas fallando antes y pasando después. Despliegue con `tools/despliegue/desplegar.sh`, una corrida real y comparación de `/cortes` contra Mercado Libre.

## Revisión independiente

Claude Fable 5.2, ronda 1 (2026-12-28): **APROBADO**, sin P0/P1. Revisó el código en `83309e8f`; no ejecutó pruebas. P2 anotados:

- Variantes que no comparten piezas (3 de 8) quedan en `stock_bajo`. Tras el despliegue se listan las abiertas que cierren por eso.
- Los días 23 al 27-dic nunca se guardaron. Tras el despliegue se comprueba que tengan filas; si falta alguno, `--backfill-dias`.
- Una abierta que sobreviva conserva el texto de stock con que nació.
- Una `terminar_prueba` abierta puede cerrarse y reabrirse si falta un día.
- `meli_ads_evaluacion` guarda tres filas al día en vez de una.
- Un fallo que se recupera el mismo día manda dos avisos.
- `docs/DEPLOY.md` y el comentario del cron se actualizan en el PR de código.
