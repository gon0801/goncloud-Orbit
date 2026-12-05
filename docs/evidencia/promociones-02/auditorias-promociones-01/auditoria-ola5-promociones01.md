# Auditoría del conjunto — PROMOCIONES 01, Ola 5 (S7 + P7)

- **Veredicto:** APROBADO. No hay P0/P1.
- **HEAD auditado:** `f705e0cd` (merge de #866), contra la base `1cf17baa` (cierre de la Ola 4).
- **PRs:** #865 (sonda S7, Amazon MX) y #866 (P7, escritura del precio rebajado de Amazon).
- **Cómo se revisó:** lectura estática del diff completo (23 archivos), contrastada con AGENTS.md, el diseño v7 (sección 8, Bloque 7, y matriz 10), el plan (S7, P7 y despliegue por olas), `desplegar.sh`, `checklist.sh` y la salida sellada de S7. No se corrieron pruebas ni se tocó producción (auditoría de solo lectura).
- **Fecha:** 2026-12-05.

## 1. Seguridad y dinero

| Punto | Resultado | Dónde |
|---|---|---|
| Permiso de reversa en `SpapiWriteClient` | OK. El constructor acepta solo `live` u `off` (`shadow` y cualquier otro valor se rechazan antes de construir). En `off`, `patch_listing` exige `_es_merge_de_reversa`: el cuerpo solo trae `productType` y `patches`; hay exactamente 1 patch con llaves `{op, path, value}`; `op=merge` y `path=/attributes/purchasable_offer`; cada entrada trae los 3 selectores y, como único contenido extra, `discounted_price: None`. Todo lo demás da `MutationNotAllowedError` antes de pedir token o tocar la red. | `app/spapi/write_client.py` |
| El motor de precios no se debilita | OK. `precio_write.construir_escritor` sigue pasando `live` fijo; su compuerta (`precio_modo_global`) vive aguas arriba y no cambió. No hay cambios en `app/precio/`, `app/config_write.py` ni `app/meli/`. | `app/spapi/precio_write.py` |
| Contrato sellado de S7 | OK, byte a byte: `productType=PRODUCT`, `op=merge`, selectores `marketplace_id` / `currency` / `audience=ALL`, `schedule` con `start_at` y `end_at` en `%Y-%m-%dT%H:%M:%SZ`, y `value_with_tax` como texto de 2 decimales (`_texto_precio` rechaza no-`Decimal`, no finitos, ≤0 y más de 2 decimales). La reversa es `discounted_price: null`. El cuerpo pasa `_exigir_cuerpo_serializable` antes de devolverse. Aceptación por `_estado_aceptado` (2xx + `submissionId` + `ACCEPTED`). | `app/promos/amazon_escritura.py`, `sonda-amazon-merge.out.txt` |
| `exige_token` antes de la conexión | OK. Las 2 rutas nuevas declaran `_token: Depends(exige_token)` antes de `ConexionEscritura`. Las cubren la prueba de introspección (ya incluye las 2 rutas) y `test_amazon_sin_token_401_antes_del_dsn`. Las rutas de P6 siguen como `Literal["meli"]`. | `app/api_promos_write.py` |
| `tx_durable` | OK en los INSERT de `crea_aceptar_amazon` y `crea_salir_amazon`, en el sello (`_sella`) y en el cierre de Amazon. `tx_durable` hace `commit()` explícito, así que las lecturas previas (`modo_actual`, `valida_clic_aceptar`) no dejan el INSERT en un savepoint fantasma. | `app/promos/acciones.py`, `app/db.py` |
| `PERMITIDOS_IMPORTAR_SPAPI_WRITE` | OK. Se agregó solo `app/promos/amazon_escritura.py`, con su razón. Los importadores reales son `precio_write`, `precio_mercado` (solo `validar_patch_listings`) y `amazon_escritura`. | `tests/test_architecture.py` |
| `app/cli.py` y `app/api_write.py` | Sin tocar. | — |
| Migraciones | Ninguna nueva. La 0110 ya trae `ventana_inicio` y `ventana_fin`, los CHECKs de pareja, orden y moneda, los dos índices únicos, el trigger «`aceptar` exige `live`» y los GRANT (`app_admin` inserta y sella; `app_ingest` cierra). Los INSERT de Amazon cumplen esos CHECKs. | `migrations/0110_*` |

## 2. Convivencia con P6 (MeLi en `live`) y con el motor (`shadow`)

- **Encender Amazon no toca a MeLi.** `_aplica_promos_escritura` fusiona plataforma por plataforma: `modo --platform amazon_mx --modo live` no cambia la llave `meli` ni `precio_modo_global`.
- **El ramal MeLi de `aplicar_accion` no cambió.** Ahora queda bajo `if plataforma == "meli"`.
- **El cierre por observación de Amazon** corre al final de `ingesta_promos` de Amazon, después de sellar la corrida, dentro de un `try/except` (no puede tumbar una foto válida) y en `tx_durable`. Mide contra `max(observed_at)` de `spapi_listing_estado_observation` con `observed_at <= started_at`. No juzga si esa lectura es anterior al sello + 2 min ni si tiene más de 36 h. Solo juzga la última acción efectiva por SKU; las anteriores cierran `terminada_sin_observar`, y las `pendiente` de más de 5 min cierran como huérfanas. Las pruebas usan la entrada real `ingesta_promos(conn, "amazon_mx", ...)`, también con `autocommit=False`.
- **Los 3 rechazos del clic están intactos** (`valida_clic_aceptar`): Listings ya dice `vigente_o_futuro`, hay un `aceptar` abierto (`pendiente`, `aceptada` o `enviada_sin_acuse`) del mismo SKU, o la lectura tiene más de 36 h. A eso se suma `SkuDesconocido` cuando no hay ninguna lectura. «Aplicar» exige `live` en dos sitios: en el código y en el trigger de la 0110.
- **El aviso de Seller Central en «Salir»** está en la plantilla en dos lugares. «Salir» queda habilitado en `off`; «Aplicar» lleva `disabled` fuera de `live`.

## 3. Despliegue en modo `off`

- **`p7.sh` y `p7-encendido.sh` son 100 % de solo lectura.** Usan `psql -U orbit_read` vía `docker exec orbit-db-1` y `curl` GET a `127.0.0.1:8010`, las mismas convenciones de `p6.sh`, que ya corrió en producción.
- Los booleanos se comparan contra `t`, sin `::text`. La llave `precio_modo_global` coincide con `config_write.py`.
- **`p7.sh`** exige `amazon_mx` y `amazon_us` en `off` (clave ausente cuenta como `off`). Compara MeLi contra su modo guardado (`off` o `live`), no lo fuerza a `off`. Revisa el formulario, «Aplicar» deshabilitado, «Salir» habilitado y el aviso de Seller Central.
- **`p7-encendido.sh`** exige las dos plataformas de Amazon en `live`, `precio_modo_global=shadow` y «Aplicar» sin `disabled`.
- **`desplegar.sh`** solo converge las llaves `ads_producto_*` del archivo de interruptores, que la Ola 5 no toca. La Ola 5 no trae migraciones, así que la marcha atrás es `git revert` + `desplegar.sh`.
- **CI y evidencia.** El repo no tiene CI de pruebas (solo `reconcile` y Devin, ambos en verde). El PR #866 trae pegada la evidencia antes y después: 17 pruebas en P7 y 347 en total pasan, `ruff`/`format` limpios y `pre-commit` (gitleaks) en Passed.

## 4. Notas P2 (no bloquean)

1. **«Aplicar» no tiene tope de precio.** Un error de dedo (por ejemplo `76.90` en vez de `767.90`) pondría el descuento en vivo hasta un «Salir». El diseño no pide un rango y la pantalla muestra la cuenta, así que no bloquea el despliegue en `off`. Recomendación antes del encendido: rechazar `precio >= precio de lista` y precios por debajo de un % razonable, o pedir confirmación.
2. **«Salir» de Amazon solo se manda desde el desplegable del simulador.** Ese desplegable lista hasta 200 productos con estimación `disponible` reciente. «Corriendo ahora» no ofrece «Salir» para Amazon. Un SKU con descuento y sin estimación fresca no se puede revertir desde la pantalla; sí desde la API o Seller Central.
3. **`p7-encendido.sh` no vuelve a comprobar `promos_escritura.meli = live`** después de encender Amazon. El código fusiona por plataforma, así que no hay riesgo, pero esa línea cerraría el ciclo.
4. **La lista permitida de la reversa no ata los valores** de `marketplace_id`, `currency` y `audience` a la plataforma del cliente. El cuerpo siempre lo arma `construir_cuerpo_merge` y quitar un descuento es la dirección segura: defensa hipotética.
5. **El cierre compara `inicio == ventana_inicio` exacto.** Si Amazon normaliza el `start_at` (por ejemplo, recorta un inicio pasado), el `aceptar` cerraría `observada_no_activa` aunque el descuento corra. Solo cambia la etiqueta, sin dinero de por medio, y un nuevo «Aplicar» lo frena `vigente_o_futuro`.
6. **Errores fuera de la tabla dejan la fila `pendiente`.** Un `SpapiAuthError` al construir `SpapiClient()` sin credenciales devuelve 500 y la fila queda `pendiente`; se cierra como huérfana a los 5 min. Mismo comportamiento que P6.
7. **Tras un «Salir» `enviada_sin_acuse` (5xx o timeout)**, el índice 2 impide otro «Salir» del mismo SKU hasta que la siguiente lectura lo cierre. Es paridad con P6 y con la tabla del diseño; Seller Central queda como alternativa.

## 5. Conclusión

El conjunto S7 + P7 cumple el contrato sellado de S7, la sección 8 (Bloque 7) del diseño v7 y las reglas de AGENTS.md revisadas (permisos sellados, `Decimal`/texto, INSERT+COMMIT antes de la red, reversa con el modo apagado, sin migraciones). Se puede desplegar con `desplegar.sh` en modo `off`. El encendido de Amazon es un paso aparte del coordinador, con `p7-encendido.sh`; antes de ese paso conviene considerar la nota P2 #1.
