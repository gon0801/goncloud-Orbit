# Precios (`/precios`)

Precios muestra, por plataforma de Amazon (amazon_us, amazon_mx), la compuerta del motor de precios, los goals por unidad, la Cobertura del catalogo y lo que el motor decidio hoy. `section.catalogo-resumen.superficie` agrupa el encabezado de la plataforma y los paneles de compuerta y Cobertura; los goals y el detalle quedan despues. Si la configuracion es ilegible, el resumen no se renderiza vacio y queda solo el error existente. En el baseline de esta skill solo se verifica la lectura: sembrar goals y Soltar escriben con `x-orbit-token`.

Desde el bloque 6A la pantalla usa el selector de plataforma compartido del bloque 1: **una plataforma por vista**. El rail de 190 px aparece en escritorio y la hoja inferior en movil; el canal visible se elige con `?plataforma=<id>` y sin parametro gana `amazon_mx`. Los ids `#bloque-seguridad-<plataforma>`, `#bloque-cobertura-<plataforma>`, `#bloque-goals-<plataforma>`, `#bloque-con-goal-<plataforma>`, `#bloque-hecho-<plataforma>`, `#bloque-no-evaluados-<plataforma>` y `#bloque-divergente-<plataforma>` existen solo para la plataforma visible y siguen el orden del contrato. El `<h2>` del encabezado nombra la plataforma visible («Amazon MX» / «Amazon US»). El estilo propio vive en `/static/css/precios.css` (incluido por `{% block estilos %}`); cero CSS/JS inline por la CSP `default-src 'self'`.

## Sub-features

- `precios-nav` abre `/precios` desde `Catálogo`; el padre del sidebar usa `aria-current="true"` y `Precios` en `nav.subnavegacion` marca `aria-current="page"`. En móvil se entra por `Catálogo` dentro de `nav#nav-mas`.
- `precios-selector` `section.selector-plataforma` con `nav.selector-plataforma-rail` (escritorio) y `button.selector-plataforma-trigger` + `div.selector-plataforma-hoja` (móvil, cierre con Escape). Cada opción enlaza a `/precios?plataforma=<id>`; la plataforma visible marca `aria-current="page"` y su detalle dice `N activas`.
- `precios-seguridad` `#bloque-seguridad-<plataforma>` (h3 `Amazon US: compuerta`): panel con chip de diagnóstico (`Sin retenciones abiertas` o `N retenciones abiertas`), modos en español («Modo global: Práctica · US: Práctica»), `Última corrida #<id> (<fecha>, <estado en español: «Completo», «Con fallas»…>): N decisiones nuevas en esta corrida · M en el día · R retenidas, E errores`, la medicion de la compuerta de esa corrida (`[data-compuerta-medicion]`: `Compuerta del día: fba 124 medidas, 0 nuevas · fbm …`; mide el dia completo; las causas e insumos de las retenciones van en español, p. ej. «movimiento masivo», «tipo de cambio»), retenciones abiertas y el boton `data-liberar-corrida` (`Soltar`) dentro de `details.detalle-progresivo`; el JS añade ahí el mini-formulario de actor, nota y token.
- `precios-cobertura` `#bloque-cobertura-<plataforma>`: contadores con etiquetas `Activas`, `Evaluadas`, `Sin objetivo` y `No evaluadas`, y debajo la ecuación `N activas = evaluadas + no evaluadas + sin objetivo + fuera de alcance` (cifras con miles). Las activas son el catalogo BUYABLE de SP-API. Sin activas solo se dice `Sin publicaciones activas hoy.` (nunca ceros inventados). El puente del bridge y su aviso van como chip de diagnóstico; las publicaciones sin goal conservan Precio y Moneda en columnas separadas.
- `precios-goals` `#bloque-goals-<plataforma>`: el TACoS va una vez arriba de la tabla (`[data-tacos]`: `TACoS Amazon MX, octubre 2026: 8.83 %`) y la sección se llama `Objetivos de Amazon MX`. Columnas de la tabla: Sel, SKU, Canal, Margen hoy, Goal, Modo (en español: «Práctica», «En vivo»), Precio objetivo, Origen envío (sin TACoS por fila). «Margen hoy» solo muestra cifra con el margen vigente (con «calculado el 27 dic» debajo); si tiene más de 48 h dice «Vencido (calculado el …)» y, si un cambio real lo invalidó, «Sin margen: <motivo>». El motivo es el del cálculo o, cuando la cuenta guardada ya no corresponde a la publicación de hoy, «cambió el precio», «cambió el costo», «cambió el SKU» o «cambió el producto». Sin cuenta calculada, raya. El formulario de metas (`form[data-precios-bar]`) vive bajo `details.detalle-progresivo` con resumen `Cambiar metas y planear`; conserva `goal_pct`, `mode`, `go_literal`, `actor`, `token`, `sin_goal`, `Planear` (submit) y `Aplicar` (deshabilitado hasta planear). El modo va en chip; los importes no se colorean.
- `precios-con-goal` `#bloque-con-goal-<plataforma>`: `N evaluadas con objetivo hoy` y la tabla con SKU, Margen hoy, Objetivo, Precio actual, Precio objetivo, Canal, Modo, Último cambio y Estado. La moneda va como etiqueta pequeña separada del importe.
- `precios-vista-previa` (`precios.js`, tras Planear): columnas SKU, Acción («Poner meta», «Cambiar meta», «Quitar meta», «Sin cambio»), Margen hoy, Meta, Precio objetivo, Bloqueo (en palabras, con su motivo entre paréntesis) y Confirmar; cifras con `Orbit.pct` y `Orbit.dinero`. Con el margen vencido o invalidado el motivo dice «el margen calculado tiene más de 48 horas» o «el último cálculo ya no da margen»; «margen de hoy» queda bloqueado sin confirmación y, si vence o se invalida entre planear y aplicar, aplicar devuelve el plan nuevo sin escribir. Aplicado dice `N metas puestas, M quitadas (lote …)`.
- `precios-movil`: a 390 px las tablas de unidades y de con-goal muestran una fila compacta (SKU y precio en la primera línea; margen, goal, modo y canal en el contexto) y ocultan el encabezado; no hay overflow horizontal del documento.
- `precios-api` `GET /api/dashboard/precios`: por plataforma, `cobertura.no_evaluadas` (motivo, count), `no_evaluados_filas` (sku, motivo, motivo_es), `no_a_la_venta`, `tacos` (`plataforma`, `mes`, `mes_es`, `pct`, o null), `seguridad.ultima_corrida.decisiones_dia` y `.medicion`. Ninguna fila de `unidades` trae `tacos`. Cada fila de `unidades` trae `margen_hoy` (solo vigente), `margen_estado` (`vigente`, `vencido`, `invalidado` o null), `margen_fecha` y `margen_motivo` (solo invalidado).

## How to get to it (user POV)

- Elegir `Catálogo` en el sidebar o dentro de `Más` en móvil y después `Precios` en la subnavegación (`<a href="/precios">`).
- Cambiar de plataforma en el rail (escritorio) o en la hoja `Cambiar` (móvil); la URL queda en `/precios?plataforma=amazon_us` (o `amazon_mx`).

## Driving it with curl

Preconditions:

- Doctor en verde. La semilla baseline incluye la configuración válida ya usada por `test_precio_pantalla.py` (`precio_aviso_dias_sin_evaluar`, antigüedad de catálogo, caps y modos), así que `/precios` y `/api/dashboard/precios` responden 200 con cobertura vacía. No se acepta un 503 como recorrido válido.
- Para ver listas no vacías, sembrar en la base desechable listings con `spapi_listing_estado_observation` BUYABLE y oferta, goals y decisiones del día. Esa ampliación no forma parte del baseline.

- **Abrir Precios.** Corre `curl -sS "$BASE/precios"`. Status 200. El HTML trae `Amazon MX: compuerta`, `Precios — cobertura, decisiones y divergencias del dia`, `data-selector-plataforma` y el `<h2>Amazon MX</h2>` de la plataforma visible.
- **Cambiar de plataforma.** Corre `curl -sS "$BASE/precios?plataforma=amazon_us"`. Status 200; solo existe `#bloque-goals-amazon_us` y el rail marca esa opción con `aria-current="page"`.
- **Cuadre de la lista.** Corre `curl -sS "$BASE/api/dashboard/precios" -o /tmp/precios.json && python3 docs/evidencia/claridad-01/E/cuadra.py /tmp/precios.json`. Sale 0 si `no_evaluados_filas` cuadra con la Cobertura y ninguna unidad trae `tacos`.
- **Proof.** Guarda HTML y JSON bajo `evidence/<run_id>/precios/`.

## Gotchas

- El motor (`app/precio/corrida.py`) decide y aplica en Amazon solo sobre el catalogo activo (`MercadoAmazon.catalogo`, BUYABLE); un goal fuera de el queda `no_evaluado(no_a_la_venta)`. Mercado Libre no filtra.
- La lista de No evaluados sale de la Cobertura en vivo: antes de la corrida del día (13:10 UTC) casi todo sale `sin decision`.
- El JSON de `/salud` reusa la misma `cobertura`; no trae `no_evaluados_filas`.
- El formulario de metas no se renderiza cuando `datos.unidades` viene vacío; planear exige al menos una unidad o la casilla `sin_goal`.
