# Auditoría del conjunto: PROMOCIONES 01, Ola 3 (P4 + P5)

**Veredicto: APROBADO. No encontré ningún P0/P1.**

- **Diff auditado:** `d021d636..c77058fc`: 6 commits, 33 archivos, +5,732/−25. Incluye PR #858 (P4) y PR #859 (P5).
- **Contrato usado:** el diseño v7 (`docs/superpowers/specs/2026-12-04-promociones-01-design.md`), las secciones P4 y P5 del plan, AGENTS.md (10 reglas), `docs/DEPLOY.md`, `tools/despliegue/desplegar.sh` y `crontab-orbit.txt`.
- **Método:** revisión estática de solo lectura. No ejecuté pruebas ni scripts del proyecto, porque es una auditoría de solo lectura. La salida a internet estaba bloqueada en la sesión, así que no pude contrastar el modelo oficial de Promotions API (ver la nota P2-1).
- **Estado en GitHub:** #858 y #859 están `MERGEABLE`. Los checks `reconcile` y Devin están en verde. El repo no tiene CI de pruebas, así que la evidencia de pruebas es la que va pegada en cada PR.

## Lo que se comprobó y está bien

### Cadena P4 → P5
`amazon.py` → `store.insertar` → `promo_observacion` → `v_promo_vigente` → `lectura.py` → `evaluacion.py` → `api_promos.py` / `ui.py` → `promociones.html` / `promociones.js`.

- **Tipos Amazon en `modelo.py`:** se registran `PRICE_DISCOUNT`, `COUPON` y `PERCENTAGE_OFF` por mercado. Ninguno es invitación y paga el vendedor. Un tipo no registrado conserva su código y queda `desconocido` (no se evalúa).
- **Mismo vocabulario en P4 y P5:** P4 proyecta Listings como `promo_ref="PRICE_DISCOUNT"`, con `clave_oferta` igual al inicio de la ventana. Es el mismo código que lee P5. La moneda viene de `moneda_de(plataforma)`, y la proyección de Listings descarta las ventanas y el `our_price` que traen otra moneda.
- **Una sola llave de fusión en todos lados:** `lectura.fusionar` y `p5.sh` usan la misma llave `(promo_ref, clave_oferta, externo)`, el mismo orden de estados y el mismo filtro `es_invitacion` + `candidata`.

### SP-API (default-deny intacto)
- Hay una sola ruta fija nueva (`/promotions/2025-12-01/promotions`) y dos plantillas (`/{promotionId}` y `/{promotionId}/selections/{selectionId}`). Ambas se validan con regex antes de salir a la red.
- Cualquier otra forma bajo `/promotions/...` lanza `SpapiNoPermitida`. No se agregó ningún POST.

### Cron y despliegue
- **Las dos líneas nuevas:** `5 6 * * *` con `job_key=promos:amazon_mx` y `10 6 * * *` con `job_key=promos:amazon_us`. Cada una lleva `cron-avisa --cada 24` y `flock -n -E 75` con su propio candado por plataforma, y escribe en el mismo log `promos.log`.
- **Instalación:** `desplegar.sh` instala el bloque con `cron_orbit`, y la guarda de procesos de `comun.sh` ya busca `app\.(cli|promos)`.
- **Código de salida:** `__main__` devuelve 1 cuando la corrida queda `ok=false`, así que `cron-avisa` avisa.

### Scripts de comprobación
- **Solo lectura:** `p4.sh` y `p5.sh` leen con `orbit_read`, hacen GET y no escriben archivos versionados.
- **Sin `::text`:** comprueban la 0109 con un booleano `t`.
- **Red de Docker:** cambian la DSN `127.0.0.1` por `orbit-db-1` igual que `p3.sh`, que ya está desplegado. `p5.sh` usa `127.0.0.1:8010`, que coincide con `docker-compose.yml`.

### Seguridad, CSP y XSS
- **Sin JS en línea:** los datos viajan en `<script type="application/json">` con `tojson` y la lógica en un archivo estático. No hay `style=` en línea.
- **Autoescape:** Jinja escapa los nombres de promociones y productos.
- **JS sin `innerHTML`:** el simulador arma los nodos con `Orbit.el` (`TextNode`) y solo hace `GET` con `Orbit.getJson`.
- **API de solo lectura:** `GET` con `ConexionLectura`, parámetros validados (`Literal`, `ge`, `gt`, `lt`) y `422` ante entradas inválidas.

### Alcance
- No hay escrituras ni botones de P6/P7, y no existe `api_promos_write.py`.
- `app/cli.py` y `app/api_write.py` no se tocaron.
- El techo de `app/etiquetas.py` sube +47, exacto (1119 → 1166).
- `evaluacion.py` es puro, con candado AST de IO y reloj.

### Dinero (Reglas 2, 3 y 4)
- **Decimal de punta a punta:** se usa `Decimal` en todo el camino y al navegador llegan cadenas. En P4 el JSON se parsea con `parse_float=Decimal`.
- **Fórmula de ganancia:** es la de la sección 6.2: `precio·(1−proporcional) − costo − envío − fee_fijo − cargo`. Cuadra con S4 (`P − C − F_eff − L − ISR − RetIVA`). Las filas S3 son transiciones negativas sin estado `disponible`, así que el lector las devuelve como `SinCuenta` y no meten sesgo de IVA.
- **Insumos iguales al prototipo:** `leer_cuentas_para_promos` usa las mismas columnas y piezas que el prototipo que corrió sobre datos reales (`fee_variable`, `fee_fijo`, `costo_normalizado`, `logistica`, `isr` y `retencion_iva`).
- **Caja «descuento mínimo»:** usa `max_discounted_price`, igual que P3 (`Rango.maximo`) y el prototipo. El precio de lista de MeLi sale de `original_price`, también igual que el prototipo.
- **Filtros de porcentaje:** `porcentaje_ui` y `Orbit.fraccionPct` reciben fracciones (`descuento`, `venta_extra`), y `pct` recibe 0–100 (`plataforma_pct`). Las escalas son correctas.

### Fallos de P4 (matriz de la sección 10)
- **403:** es fatal, con el motivo «falta rol».
- **401 y 429 agotado:** son fatales.
- **5xx y errores de red:** se reintentan 3 veces.
- **Listings de más de 36 h:** la corrida queda `ok=false` antes de gastar cuota.
- **Frescura por SKU:** Listings escribe una fila por SKU en cada corrida, así que el filtro de 36 h por SKU es válido.
- **Lote atómico:** la inserción y el sello van en la misma transacción. Si falla, la corrida queda `ok=false` y sin filas.

## Notas P2 (no bloquean)

1. **Promotions API: `limit=100` y `updateDateAfter` sin contrastar con el modelo oficial.**
   - La sonda real solo probó `limit=50`, sin `updateDateAfter`. El código manda `limit=100` y `updateDateAfter=finished_at.isoformat()`, que lleva microsegundos y `+00:00`.
   - El despliegue lo detecta: la ingesta real usa `limit=100`, y la relectura de `p4.sh` usa `updateDateAfter` justo después de la primera corrida `ok`. Si Amazon rechaza cualquiera de los dos, `p4.sh` falla y la ola se detiene («Marcha atrás»).
   - Al desplegar, conviene mirar esa salida con atención.
2. **`p4.sh` puede dar un FALLA falso con promociones cerradas.** La relectura usa como `updateDateAfter` la corrida recién terminada, mientras que la ingesta usó la anterior. Si hubiera en la vista una promoción `CANCELLED`/`EXPIRED` con fin futuro, el script fallaría sin que haya un error real. Hoy hay 0 promociones.
3. **Corrida abierta sin sellar.** `amazon.py` crea `SpapiClient(...)` después de `abrir_run` y fuera del `try`. Si faltan credenciales, la corrida queda abierta sin sellar. No bloquea las siguientes, porque no hay índice único de corridas abiertas, y `cron-avisa` avisa por el código 1.
4. **Moneda del precio fijo.** `_monto_moneda` valida que la moneda sea MXN o USD, pero la descarta. Un precio fijo en otra moneda que la del mercado se guardaría con la moneda de la plataforma. Hoy hay 0 promociones y MX publica en MXN. Es una defensa de la Regla 4.
5. **Simulador con producto de otra plataforma.** `simula()` no comprueba que `listing_id` sea de la plataforma pedida, y `evaluar` no compara `base.moneda` con `oferta.moneda`. Una URL armada a mano (por ejemplo `plataforma=amazon_us` con un `listing_id` de MeLi) mostraría una cuenta en MXN rotulada USD. Es solo lectura y no guarda nada; el selector de la pantalla solo ofrece productos de la plataforma.
6. **Símbolo de pesos/dólares.** El simulador en JS pinta los montos sin `$` (`Orbit.dinero`) y la plantilla los pinta con `$` (`dinero_miles_ui`). Es cosmético.
7. **Lista del simulador cortada.** `LIMITE_SIMULADOR=200` corta la lista por `listing_id` cuando una plataforma tiene más de 200 cuentas frescas.
