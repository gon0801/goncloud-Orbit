Revisión adversarial **Ronda 2** (solo lectura) de [2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md) y la precisión de §8 en [2026-12-04-promociones-01-design.md](docs/superpowers/specs/2026-12-04-promociones-01-design.md) contra el código vigente.

### Estado de las correcciones de Ronda 1
- **Resueltas limpiamente (sin P0/P1 nuevo):**
  - **#2 (P7 `SpapiWriteClient` en `off`):** permiso de reversa acotado a `"discounted_price": None` y actualización de `tests/test_spapi_write_client.py` y `PERMITIDOS_IMPORTAR_SPAPI_WRITE`.
  - **#3 (P3/P6 conteo de tablas):** `verify/Launch.md` y `verify/Doctor.md` (103 → 104 → 105), alineado con [test_schema_docs.py](tests/test_schema_docs.py#L28-L54).
  - **#4 (P1 `parse_float=Decimal` y suites DB):** `llamar_json_spapi` en [app/spapi/_ingesta.py](app/spapi/_ingesta.py#L130-L151) (`sanear` en [client.py](app/spapi/client.py#L163-L173) preserva `Decimal`) y `ORDEN`/`ORDEN_M1`.
  - **#6 (P5):** fixture versionado para `prototipo.evaluar`, `leer_cuentas_para_promos` sin emitir motivos (evita el candado AST de [test_precio02_contratos.py](tests/test_precio02_contratos.py#L405-L462)), navegación/CSP/`app/ui.py` (805 líneas, dentro del techo 900) y separación entre `orbit-verify` y `despliegue/p5.sh`.
  - **#10 (Marcha atrás):** alineado con [comun.sh](tools/despliegue/comun.sh#L384-L406) (`rollback.sh` antes del primer dato; `git revert` + `desplegar.sh` después).
  - **Parcialmente resueltas (#1, #5, #7, #8, #9):** las correcciones introdujeron o dejaron abiertos **6 bloqueantes P1** nuevos verificados abajo.

---

## Hallazgos P1 (bloqueantes)

### 1. [P1] P2 — Contradicción ejecutable entre `_ejecutar_cas` y `reversas.revertir_lote` con promoción activa
- **Sección del plan:** P2 ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L149-L152), [#L163](docs/superpowers/plans/2026-12-04-promociones-01.md#L163)).
- **Evidencia:**
  - `plan:149-152` exige usar `Mercado.estado_vivo` en `_ejecutar_cas` (frenando `en_promocion` con `saltado("en_promocion")`, [diseño:272](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L272)) y, a la vez, afirma para `reversas.revertir_lote`: «que confirma contra `precio_lista or precio`. Así una reversa no se salta en falso por una promoción.»
  - En el código real, `_revertir_una` ([app/precio/reversas.py](app/precio/reversas.py#L295-L317)) actualiza el cambio original `enviado` a `confirmado` (`:308-314`) e **inmediatamente llama** a `revertir_fila_fn` = `_revertir_fila` ([app/precio/cambios.py](app/precio/cambios.py#L432-L489)), que delega en **`_ejecutar_cas`** (`cambios.py:471`).
  - Si `_ejecutar_cas` frena todo `en_promocion`, `revertir_lote` **sí salta** la reversa con `saltado("en_promocion")` justo después de confirmar el original — contradiciendo `plan:152` y `plan:163`. Y si `_revertir_fila` omitiera la guarda para escribir PUT sobre una publicación en promoción de MeLi, contradiría [diseño:392](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L392) (§11 punto 1: el bloque 0 evita mandar PUT de precio sobre un item en promoción de MeLi).
- **Corrección concreta:** Fijar en `plan:152` y `plan:163` el contrato coherente con §11 punto 1: `reversas._revertir_una` compara contra `precio_lista or precio` para **confirmar** el cambio `enviado` previo (sin quedar trabado en `precio_vivo_distinto`), y a continuación `_ejecutar_cas` devuelve `saltado("en_promocion")` tanto en `aplicar` como en `_revertir_fila`/`revertir` (sin escribir sobre la promoción; para revertir, primero se sale de la promoción). Actualizar la aserción de la prueba `plan:163` en ese sentido.

---

### 2. [P1] P2 — Borrar `precio_vivo` rompe `tests/test_precio_sonda.py` (omitido en el plan y fuera del `rg`)
- **Sección del plan:** Reglas ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L53), [#L75](docs/superpowers/plans/2026-12-04-promociones-01.md#L75)) y P2 ([#L138-L145](docs/superpowers/plans/2026-12-04-promociones-01.md#L138-L145), [#L149](docs/superpowers/plans/2026-12-04-promociones-01.md#L149)).
- **Evidencia:**
  - La corrección de Ronda 2 optó por borrar `precio_vivo` del puerto y migrar [tools/precio_sonda.py](tools/precio_sonda.py#L59-L119) a `estado_vivo`.
  - [tests/test_precio_sonda.py](tests/test_precio_sonda.py#L73-L84) inyecta `_MercadoSondaFalso`, que solo implementa `precio_vivo`, en 6 tests (`:105-318`). Como [tests/test_precio_sonda.py](tests/test_precio_sonda.py#L30) solo carga `0001_initial.sql`, tampoco aparece en el `rg -l "0054_precio02_base|0035_spapi_listings" tests` de `plan:75`. Rompe CI en P2.
- **Corrección concreta:** Incluir `tests/test_precio_sonda.py` en la lista de archivos de P2 (migrar `_MercadoSondaFalso` a `estado_vivo`), y señalar explícitamente que los mocks de `precio_vivo` y las redes falsas de `MercadoAmazon` (que ahora hacen GET de Listings además de Pricing en `estado_vivo`) se actualizan en las suites ya listadas (`test_precio_corrida.py`, `test_precio_write.py`, `test_precio02_mercado.py`, `test_precio02_mercado_meli.py`).

---

### 3. [P1] P1 y P3 — Predicados de `despliegue/p1.sh` y `despliegue/p3.sh` rotos o que mutan archivos versionados y detienen Olas 1 y 2
- **Sección del plan:** P1 ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L125-L127)) y P3 ([#L201-L203](docs/superpowers/plans/2026-12-04-promociones-01.md#L201-L203)).
- **Evidencia:**
  1. **`p3.sh` falla con certeza (`plan:202`):** exige `llamadas` entre **140 y 160**, pero `promos_meli` solo ejecuta las 3 lecturas de [diseño:223-225](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L223-L225): 1 (`users/{seller}`) + ~13 (`promotions/{id}/items` en 3 estados sobre 4 promos, 2 páginas en DEAL) + 71 (`items/{id}` activos) = **~85 llamadas** (el ~150 salía de [extraer.sh](docs/evidencia/promociones-01/extraer.sh#L71-L73), que hacía además 71 llamadas a `/items/{id}` para `original_price`). Además, invocar `extraer.sh` en `p3.sh` (`plan:203`) sobrescribe el archivo versionado `sonda.out.txt` ([extraer.sh:199](docs/evidencia/promociones-01/extraer.sh#L199)), dispara llamadas a Amazon y **no** unifica lecturas 2 y 3 ([sonda.out.txt](docs/evidencia/promociones-01/sonda.out.txt#L2-L8): 29 `LIGHTNING` por promoción vs 32 por publicación).
  2. **`p1.sh` falla en falso y compara métricas distintas (`plan:126-127`):**
     - `plan:126` exige «`our_price` lleno en todo SKU que respondió 200», pero [app/spapi/listings.py](app/spapi/listings.py#L155-L164) no inserta filas para respuestas 200 sin `summaries` (`EstadoOmitido("sin_summary")`), y nunca se verificó (Regla 8) que los 428 SKUs 200 (incluidos cerrados/inactivos) traigan todos `purchasable_offer.our_price` (`listings_descuentos.sh` solo imprimió los 21 con descuento). Un solo SKU cerrado sin oferta detiene la Ola 1.
     - `plan:127` exige cuadrar `descuento_estado` por plataforma con una corrida de [listings_descuentos.sh](docs/evidencia/promociones-01/listings_descuentos.sh#L11-L35), pero ese script sobrescribe el archivo versionado `listings_descuentos.out.txt` (`:11`), pide solo `includedData=attributes` (sin `summaries`, `:21`), no cuenta `ninguno` y suma por **ventana** en todas las audiencias (`ALL` y `B2B`, `:30-35`) en lugar de clasificar por **SKU** en audiencia `ALL`.
- **Corrección concreta:**
  - En **`p1.sh`**: validar sobre las filas del run de hoy `ilegible = 0`, `precio_original_estado IS NOT NULL`, `our_price IS NOT NULL` en SKUs con `status` comprable (`BUYABLE`, o confirmar antes con `SELECT`/GET la cobertura exacta en producción — Regla 8), y comparar en memoria (sin sobrescribir `listings_descuentos.out.txt`) el conteo por **SKU** de `descuento_estado` en audiencia `ALL` sobre SKUs con `summaries` contra una consulta puntual de solo lectura.
  - En **`p3.sh`**: ajustar el rango de `llamadas` a lo medido (p. ej. `>= activos + 5` y `<= activos + 30`, hoy ~75–100) y comparar los tipos y conteos de `v_promo_vigente` contra un chequeo propio de solo lectura (en memoria, sin sobrescribir `sonda.out.txt` ni llamar a Amazon) que compare las mismas fuentes (`por_promocion` y `por_publicacion`) por separado o ya unificadas con la misma regla de `v_promo_vigente`.

---

### 4. [P1] P6 y P7 — `despliegue/p6.sh` y `despliegue/p7.sh` fallan en producción por 0 promociones activas y por clave `promos_escritura` ausente
- **Sección del plan:** Base ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L12)), P6 ([#L348-L349](docs/superpowers/plans/2026-12-04-promociones-01.md#L348-L349), [#L360-L364](docs/superpowers/plans/2026-12-04-promociones-01.md#L360-L364)) y P7 ([#L426](docs/superpowers/plans/2026-12-04-promociones-01.md#L426)).
- **Evidencia:**
  - `plan:364` exige que `despliegue/p6.sh` (contra producción) compruebe que «`GET /promociones` responde 200 y trae el botón «Salir»».
  - Pero en producción hoy hay **0 promociones activas ni `pending`** en Mercado Libre ([plan:12](docs/superpowers/plans/2026-12-04-promociones-01.md#L12), [diseño:38](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L38), [sonda.out.txt:8-9](docs/evidencia/promociones-01/sonda.out.txt#L8-L9)), y «Salir» solo se dibuja en filas de «Corriendo ahora» (`plan:348-349`, [diseño:367](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L367)). Con 0 promociones activas, `p6.sh` falla seguro al desplegar la Ola 4.
  - Además, `plan:363` (`p6.sh`) y `plan:426` (`p7.sh`) exigen que la configuración vigente diga `promos_escritura.<plat> = off`, pero ni `0110` ni el despliegue siembran esa clave en `config_version` (clave ausente = `off` fail-closed).
- **Corrección concreta:** En `p6.sh` y `p7.sh` validar el modo efectivo `off` (clave `promos_escritura.<plat>` ausente o igual a `'off'`). En `p6.sh`, comprobar que `GET /promociones` responde 200 y muestra «Aplicar» deshabilitado por modo `off` sobre las invitaciones abiertas (y el botón «Salir» solo cuando existan filas en «Corriendo ahora»; el caso con filas activas en `off` ya queda cubierto por `orbit-verify drive-promociones` en `plan:359`).

---

### 5. [P1] P6 ↔ P7 — `0110` omite `ventana_inicio`/`ventana_fin` y el alcance de `superada` choca con `clave_oferta` en Amazon
- **Sección del plan:** Base ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L8)), P6 ([#L320-L325](docs/superpowers/plans/2026-12-04-promociones-01.md#L320-L325)) y P7 ([#L397](docs/superpowers/plans/2026-12-04-promociones-01.md#L397), [#L411](docs/superpowers/plans/2026-12-04-promociones-01.md#L411), [#L414](docs/superpowers/plans/2026-12-04-promociones-01.md#L414)); diseño §8 ([2026-12-04-promociones-01-design.md](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L126-L127), [#L302](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L302), [#L340-L344](docs/superpowers/specs/2026-12-04-promociones-01-design.md#L340-L344)).
- **Evidencia:**
  1. `plan:320` restringe P6 a «la sección 8 del diseño **para Mercado Libre**» sin mencionar las columnas `ventana_inicio` y `ventana_fin` en `0110_promociones01_acciones.sql`, pero P7 no crea migración (`plan:8`, `plan:397`) y exige reutilizar `promo_accion` con `ventana_inicio` y `ventana_fin` (`plan:414`).
  2. La precisión nueva de `superada` (`plan:325`, `diseño:302`) cierra la acción contraria anterior «de la misma oferta» `(platform, promo_ref, clave_oferta, externo)`. En Amazon, el diseño define `clave_oferta` como el inicio de la ventana (`diseño:126-127`, `diseño:340`), mientras «Salir» (`merge` con `null`) quita **todas** las ventanas del SKU (`diseño:343`). Si en `promo_accion` Amazon usa `clave_oferta = ventana_inicio`, entonces: (a) un «Salir» con `clave_oferta = ""` no marca `superada` el `aceptar` previo, dejando el SKU bloqueado para volver a «Aplicar» hasta el día siguiente (`plan:411`); o (b) en el ciclo `aceptar(fecha 1) → salir(fecha 1) → aceptar(fecha 2)` el mismo día, el segundo `aceptar` no marca `superada` el `salir(fecha 1)`, que al día siguiente cierra en falso como `observada_no_activa` (reversa fallida en pantalla).
- **Corrección concreta:**
  1. Especificar en P6 que `0110_promociones01_acciones.sql` crea desde el inicio `ventana_inicio timestamptz` y `ventana_fin timestamptz` (con `CHECK` de pareja/orden cuando estén presentes).
  2. Fijar en P6/P7 que, para Amazon `discounted_price`, las filas de `promo_accion` usan una clave de oferta constante por SKU (`promo_ref = 'discounted_price'`, `clave_oferta = ''`, ya que las fechas viven en `ventana_inicio`/`ventana_fin` y solo hay una ventana a la vez por SKU): así los dos índices únicos, la transición a `superada` y el cierre por observación cubren el SKU completo incluso si cambian las fechas en el mismo día.

---

### 6. [P1] S5 y S7 — Brecha en `finally` ante un timeout HTTP simple en el POST (S5) o en el `replace +0.01` (S7)
- **Sección del plan:** S5 ([2026-12-04-promociones-01.md](docs/superpowers/plans/2026-12-04-promociones-01.md#L295-L299)) y S7 ([#L383](docs/superpowers/plans/2026-12-04-promociones-01.md#L383), [#L387-L390](docs/superpowers/plans/2026-12-04-promociones-01.md#L387-L390)).
- **Evidencia:**
  - **S5 (`plan:299`):** si el POST del paso 2 hace timeout tras haber sido aceptado por MeLi y la propagación tarda unos segundos (justo por eso el paso 3 sondea hasta 2 minutos, `plan:295`), un GET inmediato en `finally` todavía puede ver `candidate`, concluir que no hay oferta `pending`/`started` y salir sin enviar el DELETE, dejando la publicación con 5 % de descuento activo.
  - **S7 (`plan:388`):** `finally` manda «el `replace` al precio original **si había cambiado**». Si el `replace` de `our_price + 0.01` del paso 3 (`plan:383`) hace timeout antes de ser observado por el GET, la bandera «había cambiado» puede seguir en falso y el `finally` omitiría restaurar `our_price`, dejando el precio movido `+$0.01`.
- **Corrección concreta:**
  - En **S5**, si se intentó el POST y no se confirmó la salida (`candidate`), `finally` debe enviar el DELETE con 3 reintentos directamente (sin condicionarlo a ver `pending`/`started` en un único GET inmediato — como dice `plan:324`, un DELETE sobre algo no aceptado falla sin daño) y confirmar con sondeo corto de GET.
  - En **S7**, `finally` debe mandar el `replace` al `our_price` original siempre que se haya **intentado** el paso 3 (es idempotente) y confirmar con GET que tanto el descuento desapareció como `our_price` volvió al valor inicial.

---

**CAMBIOS REQUERIDOS**
