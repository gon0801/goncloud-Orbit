# Envíos (`/envios`)

Envíos muestra los pedidos de los últimos 30 días de Amazon MX, Amazon US y Mercado Libre y dónde va cada envío. Es solo lectura: no hay formularios que escriban ni JavaScript propio de la pantalla.

## Sub-features

- `envios-nav` abre `/envios` desde la subnavegación de Catálogo (después de Reputación) y marca `aria-current="page"` en el enlace exacto; el padre Catálogo lleva `aria-current="true"`. El header solo trae `button#btn-tema`, sin leyenda de zona, watermark ni chip de alcance, y el subtítulo `Pedidos de los últimos 30 días y dónde va cada envío · solo consulta`.
- `envios-resumen` `section.catalogo-resumen.superficie` contiene lecturas, atrasos y vencimiento antes de vistas y filtros.
- `envios-contador` `span#envios-contador` en el sidebar y `[data-rol="envios"]` en la barra móvil: `shell.js` los llena desde `GET /api/envios/contador`. Solo aparecen cuando hay envíos que requieren atención; en cero o con error quedan ocultos.
- `envios-lecturas` `p#envios-lecturas`: la última lectura correcta por mercado (`Amazon MX: 24 nov, 22:00` o `sin lectura correcta`) con el chip `Atrasada` si pasó más de 8 h o nunca hubo.
- `envios-atraso` `p#envios-atraso` (solo si algún mercado está atrasado): `Lectura atrasada: Amazon US, Mercado Libre. …`. Las demoras de ese mercado se calculan solo hasta su última lectura.
- `envios-vencimiento` `p#envios-vencimiento`: `Mercado Libre, en toda la historia: M en Cerrado por vencimiento, sin confirmar entrega (pasaron más de N días desde la compra sin un estado final).` M no se limita a los 30 días de la lista; N es `envios_meli_dias_cierre` de la config vigente (90 sin la clave). Con un valor inválido `/envios`, `/api/envios` y el contador responden 503 con el motivo.
- `envios-vistas` `nav[aria-label="Vistas"]`: `Requieren atención (N)`, `En curso (N)` (por defecto), `Cerrados (N)`, `Todos (N)`. Los conteos no cambian con los filtros.
- `envios-plataforma` `div.selector-plataforma-layout` con el parcial `_selector_plataforma.html`: rail `.selector-plataforma-rail` de 190 px en escritorio y `.selector-plataforma-picker` con hoja inferior en móvil. Opciones: «Todas» (vista completa, la de por defecto), Amazon MX, Amazon US y Mercado Libre, con la última lectura como detalle. Cada enlace conserva `vista`, `tipo`, `estado` y `q`, y usa `?plataforma=`. La plataforma activa lleva `.seleccionada` y `aria-current="page"`.
- `envios-filtros` `form.filtros[action="/envios"]` (GET): `input[name="q"]` (pedido, guía o SKU; busca un fragmento sin distinguir mayúsculas), `select[name="tipo"]`, `select[name="estado"]`, `input[type="hidden"][name="vista"]`, `input[type="hidden"][name="plataforma"]` (lo elige el rail), botón `Filtrar` y enlace `Limpiar`. La plataforma ya no es un `select` del formulario: el rail es el selector intencional. Un valor ajeno en `vista`, `plataforma`, `tipo`, `estado` o `page=0` da 422.
- `envios-lista` `article.envio-tarjeta[data-envio="<referencia>"]`, una sola tarjeta por envío (el atributo `data-envio` no se duplica). Chip de motivo (`chip alerta`, solo si requiere atención) y chip de estado con tono semántico (`.envio-chip-ok|aviso|alerta`), mercado y tipo de envío, pedidos (y `Venta en carrito` en Mercado Libre), productos `cantidad × título · SKU`, plazo corto en `.envio-plazo`, paquetes (`Paquete 1 de 2`, transportista, guía, `Despachado`) y `details.envio-detalle` con todas las fechas (`Comprado`, `Despachar antes de`, `Entrega prometida`; `Entrega límite`, `Entregado` y `Devuelto` solo si vienen). Un dato que la fuente no mandó se ve como `—`. Orden: primero los que requieren atención, luego por plazo más próximo; sin plazo corriendo (por ejemplo `Enviado sin confirmación` y `Esperando recolección en agencia`) al final.
- `envios-movil` por debajo de 40rem oculta `.envio-encabezado` y reordena la misma tarjeta a dos columnas: pedido e indicador de estado en la primera línea, producto en la segunda, plazo, paquete y detalle debajo. Sin overflow horizontal a 390 px.
- `envios-vacio` sin resultados dice `Sin envíos con esta vista y estos filtros.`; si hay búsqueda fuera de `Todos`, ofrece `Buscar en todos los envíos`.
- `envios-paginas` `nav[aria-label="Páginas"]`: 50 envíos por página; los enlaces conservan vista, plataforma y filtros.
- `envios-css` el diseño vive en `static/css/envios.css` (incluido por `{% block estilos %}`) y usa los tokens de `dashboard.css`; no hay CSS ni JS inline.

- `envios-api` `GET /api/envios` (mismos parámetros): `generado_el`, `ventana_dias`, `lecturas`, `resumen` (conteo por vista), `vencimiento` (`dias_cierre`, `cerrados`), `total`, `page`, `paginas`, `envios` (códigos crudos). `GET /api/envios/contador`: `{"atencion": N}`, igual a `resumen.atencion`.

## How to get to it (user POV)

- Elegir `Catálogo` en el sidebar o en el menú móvil Más y después `Envíos` en `.subnavegacion`. El contador móvil de Catálogo usa `[data-rol="envios"]` y el del sidebar `#envios-contador`.

## Driving it with curl

Preconditions:

- Doctor en verde. La semilla baseline no trae envíos ni corridas: `/envios` responde 200, avisa las tres lecturas atrasadas y la lista llega vacía.
- Para ver tarjetas, sembrar en la base desechable corridas `ingest_run` (`spapi_orders` con `platform` `amazon_mx`/`amazon_us`; `envios_meli` con `meli`; `ok = true`) y envíos con `app.envios.store.guardar`.

- **Abrir Envíos.** Corre `curl -sS "$BASE/envios"`. Status 200, `data-pantalla="envios"`. Sin `plataforma`, el rail marca «Todas» y la lista trae las tres plataformas.
- **Elegir plataforma.** `curl -sS "$BASE/envios?vista=todos&plataforma=meli"` es el mismo filtro que dispara el rail; conserva la vista y no duplica tarjetas.
- **Filtrar.** Corre `curl -sS "$BASE/envios?vista=todos&plataforma=meli"`: solo tarjetas de Mercado Libre.
- **Lado JSON.** `curl -sS "$BASE/api/envios?vista=atencion"` debe listar las mismas referencias que las tarjetas y `curl -sS "$BASE/api/envios/contador"` el mismo número que `Requieren atención (N)`.
- **Proof.** Guarda HTML y JSON bajo `evidence/<run_id>/envios/`.

## Gotchas

- La ventana va por la fecha del pedido: un envío de un pedido de hace más de 30 días no se lista aunque siga abierto.
- Por la misma ventana, un vencido nunca aparece como tarjeta (el filtro `estado=cerrado_sin_confirmar` llega vacío): se ve en `#envios-vencimiento`.
- Un envío de Mercado Libre sin leer o ilegible hace que la corrida no cuente como lectura correcta. No pasa con un envío abierto comprado antes de la ventana de 30 días que ya no viene en la búsqueda (queda como `envio_viejo_no_leido` o `envio_viejo_ilegible`, con aviso en `/salud`), salvo que se haya pedido con `--releer`.
- `ready_to_ship/in_hub` e `in_packing_list` clasifican como `En camino` (transición real en producción: `in_hub` → `in_packing_list` → `shipped`).
- Un mercado sin lectura reciente no marca demoras nuevas: revisa `#envios-lecturas` antes de concluir que todo va a tiempo.
- FBA, Full, DHL sin confirmación de entrega y `Esperando recolección en agencia` no cuentan como entrega atrasada.
- `orbit-verify drive-secundarias` incluye `/envios` y exige HTTP 200, `data-pantalla` y navegación activa.
