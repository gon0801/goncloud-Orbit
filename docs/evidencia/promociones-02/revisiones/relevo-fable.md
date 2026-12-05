# Relevo de contexto limpio (ronda 1 de 2): plan PROMOCIONES 02

- **Plan revisado:** `docs/superpowers/plans/2026-12-05-promociones-02.md` en la rama `docs/promociones-02-plan` (`22e793d1`, base `6be88676`).
- **Revisor:** Fable 5.2, sin contexto previo. Distinto del implementador y del revisor de las tres rondas (Gemini Neon).
- **Resultado:** no queda ningún P0/P1 real. Hay 9 notas P2 que no frenan el merge.

## Cómo se revisó

- Lectura completa del plan, de la ronda 3 de Neon y de los títulos de las rondas 1 y 2.
- Contraste contra el código de esta rama, leído entero: `app/promos/acciones.py`, `amazon_escritura.py`, `lectura.py`, `modelo.py`, `meli.py`, `store.py`, `evaluacion.py`, `__main__.py`, `app/api_promos_write.py`, `app/api_promos.py`, `app/static/js/promociones.js`, `app/templates/promociones.html`, `app/meli/precio_mercado.py`, `app/meli/client.py`, `app/meli/promo_write_client.py`, `migrations/0110_promociones01_acciones.sql`, `migrations/0108_promociones01_lista.sql`.
- Por partes: `app/precio/cambios.py` (280-296 y 600-660), `tests/test_architecture.py` (techos y candados de promos), `tests/test_arq_precio_m.py` (180-270), `tests/test_api_promos_write.py`, `tools/despliegue/desplegar.sh`, `comun.sh` y `rollback.sh`, el crontab y la sección 8 del diseño.
- Evidencia real usada: `docs/evidencia/promociones-01/sonda.out.txt`, `sonda-meli-escritura.out.txt` y `despliegue/ola1-p1.md`, `ola2-p2-p3.md`.
- **No se hizo:** no se corrieron pruebas (el plan no trae código) ni se tocó producción. `app/precio/reversas.py` solo se consultó por búsqueda (línea 271).
- Grafo: esta copia no tiene `graphify-out/graph.json`. El del checkout principal es del 27 de noviembre y no cubre el código de promociones, así que la revisión se hizo con lectura directa.

## Las cinco áreas pedidas

### 1. Arreglo de la ronda 3 (A2, `tipo`): completo

Todos los caminos que mandan o validan `tipo` quedan cubiertos por la línea 125 del plan:

| Camino | Dónde | Qué dice el plan |
|---|---|---|
| Cuerpo único de «Aplicar» y «Salir» | `app/static/js/promociones.js:160-166` | Se borra `tipo` |
| `CuerpoAplicar.tipo` obligatorio | `app/api_promos_write.py:52` | Se borra |
| `CuerpoSalir.tipo` opcional | `app/api_promos_write.py:63` | Se borra |
| `salir_promocion` pasa `tipo=cuerpo.tipo` | `app/api_promos_write.py:139` | Se borra con el parámetro |
| `crea_salir(tipo=...)` confía en el cuerpo | `app/promos/acciones.py:323, 336-344` | Siempre `_tipo_de_la_oferta` |

- `aplicar_promocion` ya no usa `tipo` (`api_promos_write.py:109-116`) y `aplicar_accion` ya saca el tipo de la observación (`acciones.py:524-526`), así que no aparece ningún requisito nuevo.
- Los modelos heredan de `BaseModel` sin `extra="forbid"`: una pestaña vieja que todavía mande `tipo` no rompe.
- No hay otro cliente de esas rutas en `app/` ni en `tools/`. Los `data-tipo` de la plantilla quedan sin uso y no estorban.
- `test_salir_usa_el_mismo_camino` (`tests/test_api_promos_write.py:150`) afirma `capturado["tipo"] == "DEAL"` y hay que ajustarla; es trabajo del PR, no un hueco del plan.

### 2. Transiciones de `promo_accion` contra el trigger de la 0110: todas permitidas

| Transición del plan | Quién la corre | Trigger 0110 |
|---|---|---|
| INSERT `pendiente` con `actor` | Web (`app_admin`) | Líneas 98-124; el INSERT es permiso de tabla (línea 276) y cubre la columna nueva |
| `pendiente → terminada_sin_observar` en el clic (A4.1) | Web | Líneas 182-197: admite `app_admin`, exige 5 min por reloj de la base; el límite lo cubre A5 |
| `enviada_sin_acuse → superada` del `salir` previo (A4.2) | Web | Líneas 207-216: solo `app_admin`; el UPDATE toca solo `estado` (línea 277) |
| `pendiente → aceptada / rechazada / enviada_sin_acuse` | Web | Líneas 174-181 |
| Cierre por observación y huérfanas | Ingesta (`app_ingest`) | Líneas 182-206, sin cambio |

- El filtro `AND estado = 'pendiente'` en `_SQL_CIERRA_HUERFANA` evita tocar una fila terminal (que daría `restrict_violation`, línea 150).
- Con ese filtro, el único `CheckViolation` posible en ese UPDATE es el del límite de 5 min, que es justo lo que A5 traduce a 409.
- Lecturas nuevas: `meli_publicacion_observation` y `spapi_listing_estado_observation` tienen SELECT para `app_admin`, `app_read` y `app_decide` (`0108:94-99`); `promo_observacion` para `app_decide` (`0109:161`) y para todos por los permisos por defecto (`0001:1521-1522`).

### 3. Escrituras a plataformas y modos: ninguna

- Los scripts `a.sh`, `b.sh` y `c.sh` solo leen (psql con `orbit_read`, GET a la app, GET a Mercado Libre).
- `estado_vivo` solo se llama en caminos de escritura real (`cambios.py:288, 583`; `reversas.py:271`); con el motor en `shadow` no agrega llamadas.
- `c.sh` dispara la ingesta de promociones, que escribe en la base de Orbit (una corrida normal y su cierre por observación), no en las plataformas.
- Nada cambia `promos_escritura` ni `precio_modo_global`.

### 4. Techos de tamaño: se respetan

- `acciones.py` (899/900): el paso 0 saca unas 250 líneas antes de sumar nada.
- Candados tras el paso 0: `test_un_solo_importador_de_promo_write_client` sigue en `{"promos/acciones.py"}` porque `aplicar_accion` no se mueve; `acciones_amazon.py` importa `amazon_escritura`, no `app.spapi.write_client`. No existe un candado de «único escritor de `promo_accion`».
- `etiquetas.py` (1180/1180): ningún paso le agrega etiquetas. Los textos nuevos van en la plantilla o en excepciones, y los motivos de salto (`moneda_distinta`, `duplicada`) son texto libre de `formato_skip_reason`.
- `app/promos/amazon.py` (826) y `precio_mercado.py` (636) tienen margen.

### 5. Comprobaciones de despliegue: ninguna falla en falso con los datos reales de hoy

- **Orden del despliegue:** `desplegar.sh` aplica la migración (paso 4) antes del código (paso 5). El código anterior inserta sin `actor` y la columna es opcional.
- **Sonda de la 0111:** se evalúa también antes de aplicar la migración (`desplegar.sh:184`) y tiene que devolver `f` sin error. La prueba `test_0111_reversa_vuelve_la_sonda_a_f` lo cubre.
- **`b.sh`, lectura viva:** la lectura por publicación devolvió solo `candidate` (`sonda.out.txt:8`: 71 `PRICE_DISCOUNT`, 70 `DEAL`, 32 `LIGHTNING`) y la corrida real tuvo `rows_skipped=0` (`ola2-p2-p3.md:259`). No hay estados desconocidos que marquen todo como promoción.
- **`b.sh`, corrida de las 13:10:** usa el total de decisiones (45 en MeLi, estable) y ya no el tiempo ni el desglose, que fue lo que falló en la Ola 2.
- **Premisa de la referencia de MeLi:** durante un DEAL `started`, `GET /items` siguió devolviendo `price=1189` (el de lista) y la oferta traía mín 237.80, máx 1129.54 y sugerido 989.99 (`sonda-meli-escritura.out.txt`). El tope de 30 % deja la banda 832.30 a 1129.54, con el sugerido dentro. No hay descuento en cascada sobre un precio ya rebajado.

## Hallazgos

### F-01 — P2 — La pantalla sin precio de referencia no está definida y `a.sh` lo da por hecho
- **Dónde:** plan, líneas 120 y 185; `app/templates/promociones.html:161-180`.
- **Por qué:** A1 dice que cada formulario muestra «X % sobre $referencia», pero no dice qué pinta cuando no hay referencia. Hoy hay 8 SKU de Amazon MX sin `our_price` (`ola1-p1.md:173`) y un DEAL que solo aparece en la lectura por promoción (71 contra 70, `sonda.out.txt:4,8`). El servidor responde 422, así que no hay daño. `a.sh` pide «los DEAL tienen Aplicar con el texto del tope» sin salida para un DEAL sin referencia o un día sin DEAL (la campaña actual vence el 6 de enero).
- **Corrección:** en A1, sin referencia el formulario muestra «sin precio de referencia reciente: no se puede aplicar desde aquí» con el botón deshabilitado. En `a.sh`, pedir «al menos un DEAL con referencia muestra el tope»; si ese día no hay ninguno, lo cubre `orbit-verify`, igual que ya se hace con LIGHTNING.

### F-02 — P2 — `evaluar()` con `ValueError` puede tumbar la pantalla entera
- **Dónde:** plan, línea 237; `app/promos/lectura.py:194-204, 317-330, 366-368`; `app/ui.py:794`.
- **Por qué:** `simula()` convierte el `ValueError` en 422, pero `carga_promociones` llama a `evaluar` por cada fila sin atraparlo. Una sola fila con moneda distinta daría 500 en `/promociones`, con los botones dentro. Hoy no ocurre: la cuenta sale en la moneda de venta y el índice de publicaciones es por plataforma (`app/promos/amazon.py:111-115`). Es defensa hipotética.
- **Corrección:** en `carga_promociones`, una fila con moneda distinta se pinta sin cuenta (`None`, «Sin precio para calcular esta opción») en vez de propagar el error. Una prueba que entre por `carga_promociones`.

### F-03 — P2 — La espera de la corrida de las 13:10 no debería frenar la ola 2
- **Dónde:** plan, líneas 77, 231 y 293-297.
- **Por qué:** `b.sh` espera la siguiente corrida programada, hasta 24 h, y el plan pide que la ola pase todas sus comprobaciones antes de integrar la siguiente. C y S8 no dependen de B.
- **Corrección:** la parte de `b.sh` que espera la corrida corre en paralelo y no frena C ni S8. Si falla, se revierte solo B.

### F-04 — P2 — Una huérfana de `aceptar` deja mandar otro «Aplicar» y un `enviada_sin_acuse` no
- **Dónde:** plan, líneas 135-138; `app/promos/acciones.py:128-132`.
- **Por qué:** en los dos casos no se sabe si la plataforma recibió el primer pedido. Solo ocurre con dos fallos encadenados (el proceso muere entre el HTTP y el sello, y David vuelve a hacer clic). El segundo pedido no apila descuentos: Mercado Libre lo rechaza o cambia el precio, y el `merge` de Amazon reemplaza la ventana.
- **Corrección:** dejar escrita la razón en la sección 8 del diseño, junto a las dos reglas que A4 ya corrige. Sin cambio de código.

### F-05 — P2 — Reintento de «Salir» tras un primer intento que sí llegó
- **Dónde:** plan, línea 137.
- **Por qué:** si el primer DELETE de Mercado Libre se aplicó y solo se perdió la respuesta, el reintento puede volver con 4xx. Quedan el `salir` viejo en `superada`, el nuevo en `rechazada` y David lee «la plataforma rechazó la acción» aunque ya salió. No hay dinero de por medio y la lectura siguiente lo aclara.
- **Corrección:** anotarlo en la matriz de PR A, fila «HTTP a MeLi o Amazon». Si se quiere, un texto más claro cuando el rechazado es un reintento de «Salir».

### F-06 — P2 — Tras un «Aplicar» de Mercado Libre, «Salir» no aparece hasta la lectura siguiente
- **Dónde:** `app/promos/lectura.py:344-347`; `app/templates/promociones.html:161-176`. Viene de PROMOCIONES 01 y no está en las auditorías.
- **Por qué:** «Corriendo ahora» sale de la última corrida, así que la oferta recién aceptada sigue como invitación (solo con «Aplicar») hasta las 12:58 UTC del día siguiente. El tope de A1 acota el daño de un error de dedo y queda el panel de Mercado Libre.
- **Corrección:** fuera del alcance de este plan. Dejarlo como seguimiento: mostrar «Salir» en la invitación cuando la oferta tiene un `aceptar` en `aceptada` o `enviada_sin_acuse`.

### F-07 — P2 — Textos y ficha de la pantalla
- **Dónde:** `app/templates/promociones.html:67`; `.cursor/skills/verify-orbit/features/promociones.md`.
- **Por qué:** con A2, «Salir… es la reversa que siempre está disponible» deja de ser cierto para los tipos que no son DEAL. El plan cambia selectores y flujos visibles (A1, A2, A8) y no nombra la actualización de la ficha de `verify-orbit`, que el repositorio exige.
- **Corrección:** ajustar esa frase y agregar la ficha a los entregables de PR A y PR C.

### F-08 — P2 — B1 trata un 400 distinto que la ingesta
- **Dónde:** plan, líneas 198-199; `app/promos/meli.py:311-312`.
- **Por qué:** la ingesta toma 400 y 404 como «publicación no elegible» y la salta. B1 toma 404 como «sin ofertas» y 400 como `PrecioVivoAusente`, que deja el cambio en `error` y cuenta para el cortacircuito. Con el motor en `shadow` no pasa nada, y en la corrida real no hubo ni un 400 ni un 404.
- **Corrección:** antes de encender el motor en Mercado Libre, decidir el 400 con evidencia. Dejarlo anotado en la matriz de PR B.

### F-09 — P2 — S8 no dice con qué lee si la respuesta es una lista
- **Dónde:** plan, línea 276; `app/meli/client.py:191-192, 212-215`.
- **Por qué:** `ClienteMeli.get` rechaza todo lo que no sea objeto y `get_lista` solo admite la ruta de promociones. «La lectura cruda que corresponda» no existe en el cliente.
- **Corrección:** decir que la sonda hace su propio GET con `httpx` y el pase del bridge, como las sondas S5 y S7, sin tocar `ClienteMeli`.

## Conclusión

El arreglo de la ronda 3 está completo. Las transiciones de `promo_accion` que el plan usa están permitidas para el rol que las corre. Nada escribe en Mercado Libre ni en Amazon ni cambia modos. Los techos se respetan con el paso 0, y ninguna comprobación de despliegue fallaría en falso con los datos reales disponibles. Las nueve notas son P2 y pueden atenderse dentro de los PR de código o quedar como seguimiento.

VEREDICTO: APROBADO
