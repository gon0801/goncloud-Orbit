# Contribucion

Contribucion muestra, por plataforma, el rango antes de comisiones, envío e impuestos
de cada campana en la ventana madura de 90d con vintage D-15 UTC. El intro dice
«Cada rango compara dos cuentas: solo el producto anunciado, o todo lo que compró ese
cliente.». El rollup suma hijas `keyword` / `product_target`; la campana no publica
fila propia. Sin JS: tarjetas y tabla server-rendered. Solo informa; el motor no la usa
(etiqueta fija).

## Sub-features

- `contribucion-nav` abre `/contribucion` desde el nav y marca `aria-current="page"`.
- `contribucion-selector` `div.selector-plataforma-layout` envuelve el rail compartido (`_selector_plataforma.html`) y el contenido. El rail de 190 px lista todas las plataformas con `?plataforma=<id>`; en movil el rail se oculta y el disparador abre la hoja inferior con opciones de al menos 48 px. Sin JavaScript, `noscript nav.contribucion-noscript` deja los mismos enlaces GET visibles en movil. Una plataforma por vista: la pedida queda visible y las demas llevan el atributo `hidden` con su resumen (segmentos y leyenda), sin tabla. La tabla solo se renderiza para la plataforma visible. Sin `?plataforma=`, manda la primera con filas; si ninguna tiene, la primera del payload. Un id desconocido cae en esa misma.
- `contribucion-resumen` una sola `section.contribucion-plataformas.rendimiento-resumen` agrupa una tarjeta por plataforma (`article.contribucion-tarjeta.superficie#contribucion-card-amazon_us` / `-amazon_mx`) con
  moneda, numero de campanas, rango de fechas, `p.contribucion-gasto` con
  `Esta cuenta incluye todo el gasto en anuncios de estos 90 días` /
  `Esta cuenta incluye el N % del gasto en anuncios de estos 90 días; del resto
  falta algún dato` / `Sin dato`, barra segmentada (`div.contribucion-segmentos`),
  conteo por clase (`ul.contribucion-clases`) y la leyenda `Antes de comisiones,
  envío e impuestos. Solo informa; el motor no la usa · MONEDA · el tipo de cambio
  aproximado se marca en la fila`. Las cabeceras `.contribucion-cab` tambien usan
  `.seccion-encabezado`.
- `contribucion-clases` cada fila y cada segmento llevan `contribucion-pos`,
  `contribucion-cruza`, `contribucion-neg` o `contribucion-sin` con textos
  `Deja dinero antes de comisiones`, `Puede ganar o perder`, `Pierde dinero` y
  `Sin dato`; la barra
  segmentada usa `<svg class="contribucion-segmentos-svg">` con `<rect>`
  `contribucion-seg-<clase>`. Los dos extremos se ordenan antes de clasificar y
  dibujar, asi que un rango invertido se lee de menor a mayor.
- `contribucion-tabla` una tabla real por plataforma
  (`table.contribucion-tabla`) con columnas Campana, Contribucion (MONEDA),
  barra de rango y Datos; solo se dibuja en la plataforma visible. En escritorio
  vive dentro de `.tabla-scroll`; a 40rem
  la tabla se reflota como fila compacta (campana e importe en la primera linea,
  rango y datos debajo) sin scroll horizontal. La cabecera se oculta, asi que
  `div.contribucion-escala-movil` repite el eje (minimo, cero, maximo) arriba de
  las filas con los mismos valores de `p.eje`.
- `contribucion-barra` `td.contribucion-col-barra` dibuja `span.contribucion-barra`
  con `<svg class="contribucion-barra-svg">` que contiene `rect.contribucion-rango`
  o `rect.contribucion-punto` cuando minimo = maximo; una fila sin dato no dibuja
  barra. La linea en 0 es `line.contribucion-linea-cero`. La fila recortada por la
  escala muestra `rect.contribucion-fuera` y `span.contribucion-real` con
  `▸ valor real: <monto>`.
- `contribucion-eje` el encabezado de la columna de barra lleva
  `span.contribucion-eje` con `.contribucion-eje-min`, `<svg>` `.contribucion-eje-cero`
  y `.contribucion-eje-max`.
- `contribucion-vacio` sin hijas con metrica madura muestra `Sin campañas con
  actividad madura en la ventana.` y conserva la tarjeta de la plataforma.
- `contribucion-api` `GET /api/dashboard/contribucion` es el mismo snapshot; cada
  plataforma agrega `gasto_total`, `gasto_cubierto`, `gasto_cubierto_pct` (entero
  hacia abajo) y `gasto_cubierto_texto`. El gasto cubierto es el gasto de las
  entidades con cifra entre el gasto de TODAS las `keyword`/`product_target` de
  la misma ventana madura; un total nulo o cero da `Sin dato`.

## How to get to it (user POV)

- Elegir `Contribucion` en el nav (`<a href="/contribucion">`).
- Abrir `http://127.0.0.1:<puerto>/contribucion`.
- Leer las tarjetas de Amazon US y Amazon MX y bajar a la tabla de cada una.

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla baseline: `Campana A` + ad_group, **sin** hijas keyword/product_target
  con metrica madura. El rango con numeros exige catalogo + ledger + FX
  (`tests/test_ui_contribucion.py`); eso no va en este fixture (regla 3).

- **Partir de Resumen.** Corre `curl -sS "$BASE/"`. Status 200 y `data-pantalla="resumen"`.
- **Seguir el nav.** Corre `curl -sS -D - "$BASE/contribucion"`. Status 200. El HTML contiene
  `data-pantalla="contribucion"`, el `h1` `Contribución por campaña`,
  `section.contribucion-plataformas`, dos `article.contribucion-tarjeta`, el
  `href="/contribucion"` con `aria-current="page"` y la leyenda de no decisoria
  cuando hay filas.
- **Leer el vacio de la semilla.** El HTML contiene `Sin campañas con actividad
  madura en la ventana.` No afirma un rango numerico contra esta semilla.
- **Cambiar de plataforma.** Corre `curl -sS "$BASE/contribucion?plataforma=amazon_us"`.
  La tarjeta `#contribucion-card-amazon_us` queda visible (sin `hidden`) y
  `#contribucion-card-amazon_mx` lleva `hidden`. En el rail, el enlace de Amazon US
  trae `aria-current="page"`. Sin parametro manda la primera plataforma del payload.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/contribucion"`. Status 200.
  `plataformas.amazon_us.filas` y `plataformas.amazon_mx.filas` son listas vacias.
  `plataformas.amazon_us.ventana.desde` / `.hasta` estan presentes (D-15-89 y D-15 UTC).
  No hay `ventana` en la raiz del JSON.
- **Proof.** Guarda HTML de `/` y `/contribucion`, el JSON y capturas 1440/390 bajo
  `evidence/<run_id>/contribucion/`. La captura móvil pasa por CDP: afirma viewport
  real de 390 px, cinco controles de la tab bar dentro de pantalla y enlaces de
  `.subnavegacion` con al menos 44 px medidos por `getBoundingClientRect()`.

## Gotchas

- Un 500 aqui suele ser migracion 0006/0007 ausente (`v_contribucion_entidad` no existe). No es "tabla vacia".
- Hueco / ausencia se pinta `—` con motivo (`tipo de anuncio que no entra al cálculo`, `sin precio`, `falta el costo o el precio de algún producto`, `faltan días de datos`, `todavía no hay ventas registradas de ese producto`, `sin tipo de cambio`, …; vienen de `motivo_contribucion` en `app/etiquetas.py`), jamas `0` ni `0.0000`. Una campana con parte del gasto sin cifra agrega `Parte de su gasto sin cifra: <motivo>` en su fila (si el mismo aviso sale en todas las filas de la plataforma, dos o más, se dice una vez arriba en `ul[data-avisos-generales]`).
- `fx_source=nearest_prior` se ve como chip `Tipo de cambio aproximado: del último día con dato` (`exact` sería `del día`; no solo `Tipo de cambio aproximado`). La semilla baseline no lo ejercita.
- Multilisting (`precio_min_multilisting`) pinta chip `Se usó el precio más bajo porque el producto tiene varias publicaciones` cuando aplica; la semilla baseline no lo ejercita. El chip y el aviso de tipo de cambio pasan a `ul[data-avisos-generales]` arriba de la tabla cuando salen en todas las filas.
- La etiqueta visible es `Antes de comisiones, envío e impuestos. Solo informa; el motor no la usa` (`ETIQUETA_CONTRIBUCION` en `app/etiquetas.py`, la misma para pantalla, API y Telegram). Aparece una vez en la tarjeta y otra en el encabezado de su tabla; nunca por fila.
- En movil la tabla se desplaza dentro de `.tabla-scroll`; el documento no debe
  desbordar a 390 px (lo comprueba `docs/evidencia/disenos-01/C/mide_390.py`).
- El estilo va por clases en `app/static/css/contribucion.css`; la CSP
  `default-src 'self'` prohibe `style` inline.
