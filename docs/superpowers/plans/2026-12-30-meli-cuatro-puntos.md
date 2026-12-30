# Cuatro puntos de la auditoría 4 de Mercado Libre — plan

Base: `master` en `69daedbc`. Encargo: `meli-cuatro-puntos.md` (lista cerrada; lo demás va como nota al issue #964). Este PR solo trae el plan. El código va en otro PR, después del veredicto.

Límites: ninguna escritura a Mercado Libre, Amazon, Shopify u Odoo; sin metas ni promociones reales de prueba; sin cambiar modos, `config_version`, el trabajo `at` 71 ni crontabs. No hay migración.

## Punto 1 — Aplicar de `/precios` ignora el clic

### Causa raíz

- `aplicar()` usa la llave `precios|plataforma|modo|huella` (`app/static/js/precios.js:196`).
- `enviarUnaVez` conserva la llave de todo envío con `ok: true` hasta recargar, y descarta el clic repetido sin mensaje (`app/static/js/formato.js:228-251`).
- `pintaAplicado` devuelve `ok: true` aunque `sembrados` y `cerrados` sean 0 (`precios.js:212-247`).
- La huella describe el **contenido** del plan, no el plan visto: no incluye bloqueos ni confirmados, y en `siembra` no lleva id de meta (`app/precio/siembra.py:341-366`). Por eso se repite cuando nada cambió, y también si el estado vuelve atrás (la meta se cierra desde otro lado y se planea lo mismo).
- `planear` reactiva el botón (`precios.js:148`) sin saber que la llave sigue tomada.

El punto de partida (0/0 devuelve `ok: false`) cubre el caso reproducido, pero no el de la huella que se repite después de un cambio real. La raíz es que la llave dura más que la petición. En `/precios` la protección contra repetir ya existe aparte: con éxito se borra `planesVistos[plataforma]` y se apaga el botón (`precios.js:213-214`), y sin plan `aplicar()` no envía (`precios.js:163-166`). La llave solo tiene que durar mientras la petición viaja.

### Cambio mínimo

1. `formato.js`: `enviarUnaVez` acepta `salida.libera`; con `!salida.ok || salida.libera` borra la llave. El botón se reactiva solo con `!salida.ok`, como hoy. Ningún otro llamador usa `libera`.
2. `precios.js`, `pintaAplicado` con `r.ok`:
   - `sembrados + cerrados === 0`: no borra el plan, no repinta (las casillas marcadas siguen), no inserta «Aplicado», y devuelve `ok: false` con «No se puso ni se quitó ninguna meta: todas las filas están bloqueadas o ya estaban así. Si una se puede confirmar, márcala y aplica de nuevo.»
   - En otro caso: igual que hoy, más `libera: true`.
3. `precios.js`, `aplicar()`: si `Orbit.enviado(llave)`, escribe «Ese plan ya se está aplicando: espera la respuesta.» y no envía. Cubre volver a planear con el envío en vuelo, donde hoy el botón queda activo y calla.
4. Actualizar `.cursor/skills/verify-orbit/features/precios.md` con el mensaje de 0/0.

El servidor no cambia: `aplicar_pedido` recalcula y responde 409 si la huella ya no coincide (`app/precio/goals_write.py:543-547`). Un error de red después de escribir sigue igual que hoy: libera, y el reintento recibe el 409 con el plan nuevo.

### Auditoría de todas las llamadas a `enviarUnaVez`

| Llamada | Llave | ¿Botón activo que ignora el clic? | Por qué | ¿Se corrige? |
|---|---|---|---|---|
| `precios.js:194` aplicar metas | `precios\|plat\|modo\|huella` | **Sí** | Ver causa raíz | Sí |
| `precios.js:298` soltar compuerta | `compuerta\|corrida` | Solo en vuelo | Cancelar y reabrir crea un botón nuevo; con éxito recarga, con fallo libera | No (es la protección de doble clic) |
| `cortes.js:176` veto, descartes, bloqueo | el `form` | No | Nadie reactiva el botón | No |
| `danadas.js:12` regresar y regresar todas | el `form` | No | Nadie reactiva el botón | No |
| `familias.js:27` crear y asignar | el `form` | No | Con éxito recarga | No |
| `productos.js:499` pasos con literal | el botón, nuevo en cada paso | No | Nadie lo reactiva | No |
| `productos.js:603` reponer | el `form` | No | `habilitaEnvio` (`productos.js:57-60`) solo toca los formularios de retiro e impulso | No |
| `productos_pausa.js:237` límites | el `form` | No | Con éxito recarga; «Nada que cambiar» sale antes (`:222-229`) | No |
| `promociones.js:197` MeLi, Aplicar/Salir | `meli\|promo\|clave\|externo` | No | Una oferta por llave (`app/promos/modelo.py:285-287,376-394`) y la plantilla pinta Aplicar **o** Salir (`promociones.html:176-209,246-249`); el tope consulta `Orbit.enviado` (`promociones.js:253`) | No |
| `promociones.js:197` filas «Corriendo» de Amazon | `meli\|\|\|SKU` | **Sí** | El formulario no lleva `data-clave-oferta` (`promociones.html:254-260`): dos ventanas del mismo SKU comparten llave, y tras Salir en una, la otra queda activa y calla | Sí |
| `promociones.js:396` formulario de Amazon | `amazon\|SKU` | No | `actualizaTopeAmazon` vuelve a apagar según la llave (`:320-323`, `:420`) | No |
| `settings.js:43` (llamado desde `:150`, `:174`, `:443`, `:460`, `:526`) | `form`, `"temporada"`, `"terminar-baja"`, botón | No | Con éxito recarga; nadie más escribe `disabled` | No |

Corrección de la fila de Amazon: añadir `data-clave-oferta="{{ fila.clave_oferta }}"` al formulario de `promociones.html:254`. El segundo clic sí se envía y el servidor contesta (acepta, o 409 con la frase del punto 3).

### Pruebas (`tests/test_escrituras_js_doble_clic.py`, `precios.js` y `formato.js` reales)

| Caso | Esperado | En la base |
|---|---|---|
| 0 puestas y 0 quitadas | Frase en español, sin «Aplicado.», botón activo; marcar una confirmación y aplicar envía con `confirmados` | rojo |
| 0/0, volver a planear (misma huella), aplicar | Envía | rojo |
| Doble clic; volver a planear con el envío en vuelo y aplicar | Una sola petición; la segunda vez avisa | verde en el conteo, rojo en el aviso |
| Éxito 1/0 y otro clic sin planear | No envía | verde |
| Éxito 1/0, planear con la misma huella, aplicar | Envía | rojo |
| Aplicar una parte → planear → confirmar el resto → aplicar | Dos peticiones, la segunda con `confirmados` | guarda (verde) |
| Plantilla de «Corriendo» de Amazon con dos ventanas del mismo SKU | Cada formulario lleva su `data-clave-oferta` | rojo |

La prueba existente `test_precios_aplicar_goals_y_soltar_compuerta` debe seguir verde sin editarse.

## Punto 2 — Una sola comparación de producto

### Cambio

En `app/estimacion_reader.py`: borrar `_cambio_de_producto` (`:584-595`); `listings` pasa a ser `{id: seller_sku}` (`:507-512`, `:566`); la última rama (`:579`) queda:

```python
elif Counter((v.sku, v.product_id) for v in variantes[lid]) != Counter(activos.get(lid, [])):
    cambios[lid] = "producto"
```

En `tests/test_precio_goals.py:309-353`, `_escenario` guarda `miembro_product_id` (el producto de la publicación), como el escritor real. Si otra siembra de prueba falla por lo mismo, se corrige la siembra, no el lector.

### Riesgo de filas sin `miembro_product_id` o sin `miembros`

Solo se comparan las cuentas `vigente`: estado `disponible` y 48 h o menos (`estimacion_reader.py:636-648`). Para esas:

- Amazon no guarda `miembros`; usa `(seller_sku, miembro_product_id)` (`:487-492`), y el escritor siempre pone el producto (`app/estimacion_siembra.py:768`). El SKU ya se comparó en la rama anterior, y la vista da `listing.product_id` para Amazon (`migrations/0054_precio02_base.sql:37-45`): mismo resultado.
- MeLi disponible siempre guarda `miembros` y `miembro_product_id` (`estimacion_siembra.py:649-651`; el trigger exige lo segundo, `migrations/0083_arreglos01_costos_sin_compuerta.sql:47-55`): con `miembros`, la comparación ya es esta misma.

### Medición en producción (solo lectura, 2026-12-30 06:20 UTC)

Se ejecutaron las dos versiones dentro de `orbit-app-1` con `ORBIT_DSN_READ`, `read_only` y el mismo `as_of`, usando el prototipo en un módulo en memoria.

| Plataforma | Vigentes antes / después | Invalidadas antes / después (estado no disponible) | Vencidas | Invalidadas por cambio |
|---|---|---|---|---|
| Amazon MX | 279 / 279 | 82 / 82 | 0 | 0 |
| Amazon US | 105 / 105 | 9 / 9 | 0 | 0 |
| MeLi | 136 / 136 | 51 / 51 | 0 | 0 |

**Publicaciones que difieren: 0.** Las 520 comparadas coinciden con la referencia del encargo. En el historial `disponible` hay 16,553 filas de Amazon MX sin `miembro_product_id`; la más nueva es del 2026-10-15 y hay 0 en las últimas 48 h, así que ninguna puede llegar a compararse. MeLi: 0 sin `miembro_product_id` y 0 sin `miembros` en 4,180. Publicaciones Amazon sin producto: 0.

El implementador **repite la medición con el código final antes de integrar** (Anexo A) y pega la salida. Si hay alguna diferencia, no se integra hasta resolverla sin quitarle margen a nadie.

### Matriz de fallos

1. **Nivel:** por publicación, y por variante dentro de ella, a `as_of`: el margen es de una publicación y MeLi cuenta cada variante activa. No hay condición de campaña, mercado ni día.
2. **Timeout, 429/500, 401/403, respuesta vacía o incompleta:** no hay llamada externa; son lecturas de base. Un error o permiso rechazado de la base levanta excepción al llamador, como hoy; no se escribe ni se marca nada. Sin miembros activos, MeLi invalida por `producto`, como hoy.
3. **Pieza vecina apagada o con lectura fallida:** sin catálogo MeLi, `listing_miembro` queda como estaba y el resultado es el de hoy. Sin estimación, las cuentas envejecen a `vencido` y no se comparan.
4. **Cambio de modo, cierre del día, reinicio a la mitad:** función de lecturas sin estado; no hay nada que quede atorado. Los modos no participan.
5. **Pruebas:** por las entradas reales `leer_cuentas_para_promos` (`tests/test_estimacion_reader.py`) y `leer_margenes_vigentes` (`tests/test_meli_fixes03_a.py`, incluidos sus casos de cambio de producto), más `tests/test_precio_goals.py`. Rojo antes: las 3 pruebas de `test_precio_goals.py` fallan con el lector nuevo y la siembra vieja (reportado en el encargo); verde al completar la siembra. Es una simplificación sin cambio de conducta, así que la prueba principal es la paridad de producción.

## Punto 3 — Frase sin jerga en Promociones

- `app/promos/libro.py:266-268` pasa a: `f"Ya se mandó {verbo} para {sujeto}. Recarga la pantalla para ver cómo va."`
- `app/promos/acciones_amazon.py:140` pasa a `sujeto=f"el SKU {externo}"` (sin `!r`).

| Sujeto (origen) | Verbo posible | Ejemplo |
|---|---|---|
| `el SKU ABC` (`acciones_amazon.py:140`) | Aplicar | Ya se mandó Aplicar para el SKU ABC. Recarga la pantalla para ver cómo va. |
| `este SKU` (`acciones_amazon.py:158`) | Salir | Ya se mandó Salir para este SKU. Recarga la pantalla para ver cómo va. |
| `esta oferta` (`app/promos/acciones.py:187,216`) | Aplicar y Salir | Ya se mandó Salir para esta oferta. Recarga la pantalla para ver cómo va. |

El verbo sale de la acción nueva (`libro.py:265`) y el índice único incluye `accion` (`migrations/0110_promociones01_acciones.sql:91-93`), así que la anterior es del mismo verbo. No cambian `AccionDuplicada`, el 409 (`app/api_promos_write.py:98`) ni el `detail=str(exc)`.

Pruebas: cambiar el texto esperado en `tests/test_promos_acuse.py:197-199` (rojo antes) y cubrir Salir de Amazon y `esta oferta` por `crea_salir_amazon` y `crea_salir`.

## Punto 4 — Guardar por qué no se leyó una publicación

### Dónde: `ingest_run.skip_reason`, sin migración

Lectores de ese campo en el repo:

| Lector | ¿Ve `meli_catalogo`? |
|---|---|
| Pantalla `/salud`, columna motivo (`app/ui_salud.py:301-321`) y su aviso (`:84-86`, `app/ingest_run.py:71-82`) | No: solo `FUENTES_SPAPI` (`app/spapi/salud.py:31`), y filtra por `source` y plataforma |
| API de salud (`app/spapi/salud.py:33-64`, `app/dashboard_salud.py:179`) | No, mismo filtro |
| Avisos y vigilante de Telegram (`app/spapi/avisos.py`, `app/spapi/vigilante.py:61`) | No, solo `FUENTES_SPAPI` |
| `tools/precio_cobertura.py:60` | Lee `id, ok`, no el motivo |
| `cron-avisa` del host (leído en `/usr/local/bin/cron-avisa`) | No lee la base ni reenvía la salida: Telegram solo dice «su última corrida falló» |

No hay vistas SQL ni plantillas que lo lean para esta fuente. El detalle técnico no llega a una pantalla ni a un Telegram.

### Formato

Se añade al final del motivo actual:

```
parcial: 3 sin leer; 3x meli: item fallo (se reintenta manana); sin leer: MLM111 red HTTP 403 | MLM222 red tiempo agotado | MLM333 base UniqueViolation
```

- Etapa `red` o `base`.
- Motivo de `red`, de una lista cerrada: `HTTP <estado>`; `HTTP 200 respuesta mal formada`; `tiempo agotado`; `error de red`; `sin respuesta (<Clase>)` para lo demás.
- Motivo de `base`: solo el nombre de la clase de `psycopg`.
- Tope de 20 entradas y después `| y N mas`; el id se corta a 32 caracteres. Unos 1,500 caracteres como máximo.
- Nunca entran `str(exc)`, URL, cabeceras, token ni cuerpo. El motivo completo sigue pasando por `sanitizar_motivo` (`ingest_run.py:46-51,119-122`).

### Cambios

- `app/meli/client.py`: atributo `ultimo_error` (`"tiempo agotado"` si `httpx.TimeoutException`, si no `"error de red"`), que se limpia junto a `ultimo_estado` en `_enviar` (`:196`, `:207`) y se asigna en el `except httpx.HTTPError` (`:218-220`). Hace falta porque sin respuesta la causa se pierde al relanzar (`:261-267`).
- `app/meli/catalogo.py`: una lista local `sin_leer` en `sincronizar`; la llenan `_lee_publicaciones` (`:414-425`, antes del aborto por 5 seguidos) y el `except psycopg.Error` (`:485-489`). Se agrega al motivo en el sello normal (`:511-521`) y en el de fallo (`:522-530`), para que una corrida abortada no pierda las causas ya vistas.
- El estado es siempre el de esa publicación: la primera petición de cada vuelta es `/items/{id}` (`catalogo.py:226`) y `_enviar` limpia antes de cualquier salida. Las visitas (`:258`) van después del parseo, así que no lo pisan.
- El 404 sigue siendo salto normal (`:415-418`). No cambian qué cuenta como fallo, `rows_skipped`, el aborto por fallos seguidos, `ok = false` ni el código de salida.

### Matriz de fallos

1. **Nivel:** el motivo se mide por publicación (cada una falla por su causa) y se guarda en la fila de la corrida, que es donde ya vive el conteo.
2. **Timeout, 429/500, 401/403, vacío o incompleto:** timeout, 429 y 5xx ya se reintentan en el cliente (`client.py:165,246-249`); agotado, la publicación cuenta como fallo con su motivo y se vuelve a leer mañana. 401 (`PaseVencidoError`), espera excesiva y plazo vencido detienen la corrida sin escribir publicaciones; se conserva lo ya anotado. 403 de una publicación cuenta como hoy y no la da de baja (sus ids siguen en el scan, `catalogo.py:503`); 403 en `/users/me` o el scan detiene. Respuesta incompleta: `HTTP 200 respuesta mal formada`. Scan truncado, sin cambio.
3. **Pieza vecina apagada o con lectura fallida:** sin pase del bridge, `_sella_sin_cliente` (`:535-539`) como hoy. Alias en conflicto o fallo al leer el mapa aborta y conserva el detalle. Base caída: no hay dónde escribir; queda el WARNING de `sellar_fallo_seguro`, como hoy.
4. **Cambio de modo, cierre del día, reinicio a la mitad:** no hay modos. Cada corrida abre su fila. Si el proceso muere, la fila queda abierta sin detalle y la siguiente corrida no depende de ella.
5. **Pruebas:** entrada real `app.meli.catalogo.main` con `ClienteMeli` real sobre `httpx.MockTransport` y PostgreSQL de prueba. Todas en rojo antes:
   - 403 en `MLM1` y timeout en `MLM2`: cada id con su motivo; `MLM2` no hereda el 403.
   - 500 agotado, JSON ilegible y error de base en el savepoint: `HTTP 500`, `HTTP 200 respuesta mal formada`, `base <Clase>`.
   - 404: sigue como salto, sin entrada en «sin leer».
   - 5 fallos seguidos: `ok = false`, el motivo de aborto más las 5 causas.
   - 25 fallos intercalados: 20 entradas y «y 5 mas».
   - El error trae un texto señuelo (URL y cuerpo): no aparece en `skip_reason`.

Nota: la corrida #3465 (2026-12-30 00:07 UTC, 15 sin leer) quedó con `ok = true` y sin `parcial:` porque corrió antes del despliegue de las 02:56 UTC. El contenedor de hoy ya trae esa conducta. Las causas de esas 15 no se pueden recuperar.

## Ejecución

PR de código desde `master`, un commit por punto:

1. `fix(precios): no perder el clic de Aplicar`
2. `refactor(margenes): una sola comparacion de producto`
3. `fix(promos): frase sin jerga al repetir una accion`
4. `feat(meli): guardar por que no se leyo una publicacion`

Cada commit con su prueba en rojo antes y verde después, pegadas en el PR. Después, `graphify update .` (hoy no existe `graphify-out/graph.json`; no se sube salida nueva si el comando no la genera).

Batería afectada (`uv sync`; `ORBIT_TEST_DSN=postgresql://orbit@127.0.0.1:55449/postgres`; Node disponible):

```bash
uv run --frozen python -m pytest -q \
  tests/test_escrituras_js_doble_clic.py tests/test_cortes_js_doble_clic.py tests/test_ola_a2_frontend.py \
  tests/test_api_precios_write.py tests/test_precio_goals.py tests/test_estimacion_reader.py \
  tests/test_estimacion_proyeccion.py tests/test_meli_fixes02_vigencia.py tests/test_meli_fixes03_a.py \
  tests/test_precio02_escenario_meli.py tests/test_meli_ads_ciclo.py tests/test_promociones*.py \
  tests/test_promos*.py tests/test_precio02_meli_catalogo.py tests/test_meli_fixes03_pr_c.py \
  tests/test_meli_fixes_01_c.py tests/test_architecture.py \
  tests/test_precio_pantalla.py tests/test_precio_corrida.py
ruff check app tests tools && ruff format --check app tests tools
```

Todo fallo se compara contra `69daedbc` en el mismo entorno. CI en verde.

### Antes de integrar

Revisión de Opus aprobada sobre el HEAD y paridad del punto 2 (Anexo A) con 0 diferencias.

### Despliegue

`docs/DEPLOY.md`, «Despliegue por el motor». Comprobar antes que `ssh goncloud` responde.

```bash
MOTOR_SHA=<sha> bash tools/despliegue/desplegar.sh --ensayo
MOTOR_SHA=<sha> bash tools/despliegue/desplegar.sh
MOTOR_SHA=<sha> bash tools/despliegue/checklist.sh
```

El 2026-12-30 no desplegar ni reiniciar `orbit-app-1` en estas ventanas UTC: 06:40-07:05, 08:10-08:35, 10:10-10:35, 11:25-11:50, 12:40-13:10, 13:30-13:50 y 14:00-14:15. `desplegar.sh` sale 75 mientras corre `spapi-diario.sh` (05:00 UTC, unos 50 min). Fuera de eso se despliega en cuanto esté listo.

### Comprobaciones posteriores

1. SHA desplegado y logs sin errores nuevos.
2. Punto 1: el `precios.js` y `formato.js` servidos traen `libera`; si hay navegador contra producción, planear **sin aplicar**.
3. Punto 2: el mismo conteo por plataforma antes y después.
4. Punto 3: el texto nuevo está en `app/promos/libro.py` dentro del contenedor.
5. Punto 4: la corrida de las 11:30 UTC. `SELECT id, ok, rows_skipped, skip_reason FROM ingest_run WHERE source = 'meli_catalogo' ORDER BY id DESC LIMIT 1` con `ORBIT_DSN_READ`. Si se termina antes, no esperar: cerrar diciendo que falta verla. Sin fallos esa noche, no habrá detalle que ver.

### Reversa

`MOTOR_SHA=<sha> bash tools/despliegue/rollback.sh`. No hay migración ni datos que deshacer; el texto extra en `skip_reason` no lo lee ninguna pieza.

## Anexo A — paridad del punto 2

`compara.py`:

```python
import os, sys, types
from collections import Counter
from datetime import UTC, datetime
from app import db, estimacion_reader as vieja

nueva = types.ModuleType("reader_nuevo")
sys.modules["reader_nuevo"] = nueva
exec(compile(SRC, "reader_nuevo", "exec"), nueva.__dict__)

conn = db.connect(os.environ["ORBIT_DSN_READ"])
conn.read_only = True
plataforma = dict(conn.execute("SELECT id, platform::text FROM listing").fetchall())
as_of = datetime.now(UTC)
antes = vieja.leer_margenes_vigentes(conn, list(plataforma), as_of=as_of)
despues = nueva.leer_margenes_vigentes(conn, list(plataforma), as_of=as_of)
print("as_of", as_of.isoformat())
for nombre, leido in (("antes", antes), ("despues", despues)):
    c = Counter((plataforma[l], m.situacion, m.cambio or "-") for l, m in leido.items())
    for k in sorted(c):
        print(nombre, *k, c[k])
dif = [
    (plataforma[l], l)
    for l in set(antes) | set(despues)
    if (l not in antes or l not in despues)
    or (antes[l].situacion, antes[l].cambio) != (despues[l].situacion, despues[l].cambio)
]
print("difieren", len(dif), dif[:50])
```

Desde la raíz, con el cambio commiteado (la versión «vieja» es la que tiene el contenedor, todavía sin desplegar):

```bash
{ printf "SRC = r'''"; git show HEAD:app/estimacion_reader.py; printf "'''\n"; cat compara.py; } \
  | ssh goncloud 'docker exec -i orbit-app-1 python -'
```

## Veredicto de revisión

Opus, corrida `79fa361a-5b66-4278-8b8c-c20adb3611db`, sobre el commit `cd31eab7`. Texto del veredicto:

- Veredicto: aprobado, sin cambios requeridos (0 P0/P1).
- Punto 1 (Aplicar en /precios): la causa raiz es correcta. Liberar la llave al recibir respuesta no reabre el doble envio, porque el exito borra el plan visto y el servidor recalcula la huella. El arreglo de las filas Corriendo de Amazon tambien es viable.
- Punto 2 (comparacion de producto): la version simplificada da el mismo resultado con los datos que hoy guarda la siembra.
- Punto 3 (frase sin jerga): los sujetos y verbos de la tabla coinciden con el codigo.
- Punto 4 (motivo de lectura fallida): el motivo corresponde siempre a la publicacion que fallo. Tambien se conserva si la corrida aborta.
- Matriz de fallos: sin huecos P0/P1.
- Sugerencia opcional: sumar tests/test_precio_pantalla.py y tests/test_precio_corrida.py a la bateria.
- Limites: revision estatica sin ejecutar pruebas ni Anexo A; no verifico medicion de produccion, cron-avisa ni ventanas de despliegue; de familias.js y danadas.js solo vio la llamada a enviarUnaVez y que no tocan .disabled; ai-review seguia en curso.

La sugerencia opcional queda incorporada en la batería de «Ejecución».
