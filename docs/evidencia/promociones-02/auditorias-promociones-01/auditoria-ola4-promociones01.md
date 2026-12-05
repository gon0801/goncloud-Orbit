# Auditoría del conjunto: PROMOCIONES 01, Ola 4 (S5 + P6)

- **Veredicto:** APROBADO. No hay P0/P1.
- **Alcance:** `git diff 016c8d1d..d904a40a` (PR #862 sonda S5 y PR #863 P6), 33 archivos, +4341/−47.
- **HEAD auditado:** `d904a40aa30fe27aaffe6c8f104a15d68934d45d`
- **Referencias:** AGENTS.md (10 reglas), plan `2026-12-04-promociones-01.md` (S5, P6, olas), diseño v7 (sección 8 y matriz 10), `desplegar.sh`, `checklist.sh`, `comun.sh` y `docs/DEPLOY.md`.
- **Auditor:** Opus 5.5, distinto del implementador. Solo lectura: no edité, no hice commits, no abrí PRs y no desplegué.

## Lo que comprobé y su resultado

### 1. Migración 0110 y su reversa
| Punto | Resultado |
|---|---|
| Compatibilidad con `migraciones_de` (desplegar/checklist) | OK: número ≥ 0076, sonda en la línea 1, reversa presente y sin `BEGIN;`/`COMMIT;` propio (corrí el mismo filtro). |
| Sonda antes de aplicar (ensayo y paso 4) | OK: **corrí** la sonda con la tabla ausente contra el laboratorio (de solo lectura) → `False`. El cortocircuito evita que `has_table_privilege` truene. |
| Sonda después de aplicar | OK: el bloque `DO` final de la migración exige exactamente las mismas condiciones. |
| Roles y GRANT | OK: usa los grupos `app_admin`, `app_ingest`, `app_read` y `app_decide`, como 0108 y 0109. `regla8-p6.txt` lo confirma en producción: `orbit_admin`, `orbit_ingest` y `orbit_read` son miembros LOGIN de esos grupos. INSERT y secuencia solo para `app_admin`; UPDATE por columna (`estado`, `acuse`, `motivo`, `sellada_en`) para `app_admin` y `app_ingest`. |
| Trigger de transiciones | OK: el tiempo se mide en UTC fijo dentro del trigger (no hay CHECK de tiempo). Bloquea DELETE y TRUNCATE (Regla 5). Los estados terminales y la identidad no se pueden cambiar. Cada sello se escribe una sola vez. Los roles quedan atados a cada transición. |
| Índices parciales únicos 1 y 2 | OK: coinciden letra por letra con el diseño. `superada` libera el índice 2, así que aceptar → salir → aceptar funciona. |
| `ventana_inicio` / `ventana_fin` (P7) | OK: van las dos o ninguna, con fin > inicio, y son inmutables. |
| Pareja de monto y moneda (Regla 4) | OK: CHECK de pareja; «aceptar» exige precio y «salir» lo prohíbe; precio > 0; la moneda tiene que ser la de la plataforma. |
| Reversa | OK: se niega si hay filas (como la 0107) y sigue la «Marcha atrás» del plan. |

### 2. Seguridad y dinero
| Punto | Resultado |
|---|---|
| `MeliPromoWriteClient` contra lo sellado en S5 | OK: POST `/seller-promotions/items/{id}` con `app_version=v2` en params y cuerpo `deal_price`/`promotion_id`/`promotion_type`, con precio a 2 decimales exactos y sin `float`. DELETE con `promotion_type`, `promotion_id` y `app_version` en `params=` y `prohibir_query=True`. No usa `/marketplace/...`. |
| Permiso por operación | OK: `aceptar` exige `live` **antes** de tocar la red; `salir` funciona en `off` y en `live`. |
| Tabla de respuestas | OK: 2xx → aceptada; 401/403 y otros 4xx → rechazada; 429 → 1 reintento honrando `Retry-After` (tope de 60 s); 5xx, timeout o error de red → `enviada_sin_acuse` sin reintento. El acuse pasa por `scrub` y por `Decimal`. |
| Candados AST (`test_arq_precio_m.py`) | OK: POST y DELETE solo en `promo_write_client.py`, cuyo único importador es `promos/acciones.py` (y ninguno en tools/). Cada candado prueba que caza una fuga sembrada. El ajuste del candado PUT (`fabrica_motor.py` → `ads/write.py` con `_mutate`) corrige un fallo que ya estaba en la base desde ARREGLOS 05 D; no afloja el carril de MeLi. |
| `exige_token` antes de la conexión | OK: las 2 rutas POST de `app/api_promos_write.py` lo declaran, hay prueba de introspección, y la query string no autentica. |
| `tx_durable` | OK: los 6 bloques están (crea_aceptar, crea_salir, _sella, cambia_modo_promos y 2 en el cierre). Probado sin autocommit. |
| `app/cli.py` y `app/api_write.py` | OK: diff vacío. |
| Protocolo | OK: INSERT `pendiente` + COMMIT, luego HTTP, luego sello. El cierre corre con la conexión de ingesta (`app_ingest`) después de sellar la corrida y no puede tumbarla. Las credenciales de producción usan la misma vía que la ingesta (`MeliCredentials.from_secrets_dir`). |
| Tipos aplicables | Solo DEAL acepta de verdad. SMART y PRICE_MATCHING no traen rango (los bloquea `crea_aceptar` y la pantalla). LIGHTNING pediría `stock` y MeLi lo rechaza con 4xx → `rechazada`, sin daño. |

### 3. Despliegue con modo `off`
| Punto | Resultado |
|---|---|
| `p6.sh` / `p6-encendido.sh` | OK: 100 % solo lectura (`psql -U orbit_read` en `orbit-db-1` y `curl` GET). Usan booleanos sin cast `::text`. Contenedor, base y puerto `127.0.0.1:8010` iguales a `p5.sh`, que pasó en la Ola 3. |
| Que `p6.sh` encuentre «Aplicar» | OK: `/promociones` abre MeLi por defecto y producción tiene 71 invitaciones DEAL con rango (S5), así que hay botones que comprobar. |
| Modo | OK: `promos_escritura` no existe en producción (config 79), así que el modo efectivo es `off`. `interruptores_de` no la toca. |
| `python -m app.promos modo` | OK: usa `ORBIT_DSN_ADMIN` → `guarda_config(platform="meli", confirma=False)` dentro de `tx_durable`. Ya hay precedente con `meli_ads/modo.py`. `proxima_config` copia la config completa, y `precio_modo_global` no se toca (`_aplica_precio_modos(None, None)` no hace nada). |
| Cron | Sin cambios: el cierre va dentro del `promos:meli` que ya existe. |

## Pruebas que corrí (laboratorio `127.0.0.1:55449`, Windows)
- `test_promociones01_p6_{esquema,aplicar,cierre,pantalla}`, `test_api_promos_write`, `test_arq_precio_m` y `test_promociones01_p5_pantalla`: **88 passed**, ninguna saltada.
- `test_architecture.py`: **109 passed, 2 skipped**.
- Sonda de 0110 con la tabla ausente: `False`, de solo lectura.

## Notas P2 (no bloquean)
1. Una `pendiente` huérfana de **salir** (o cualquier otra después de una caída del proceso) bloquea esa oferta hasta la siguiente lectura de `promos:meli`, que es diaria a las 12:58 UTC, no a los 5 min. `crea_salir` solo cierra huérfanas de **aceptar**. El diseño lo acepta («la lectura la cierra»); conviene cerrar ahí cualquier `pendiente` de más de 5 min.
2. `_sella` no revisa `rowcount`. Si la fila ya se cerró como huérfana, el acuse se pierde en silencio y la acción contraria todavía podría quedar `superada`. Hace falta un HTTP de más de 5 min (2 fallos o más).
3. `crea_salir` compara el reloj de Python con el `now()` del trigger. Justo en el límite de 5 min, el `CheckViolation` no está mapeado → HTTP 500; reintentar funciona.
4. Un precio con más de 2 decimales pasa `crea_aceptar` y falla en `_texto_precio` **después** del INSERT + COMMIT: responde 422 y deja una huérfana, sin HTTP enviado. En el navegador lo evita `step=0.01`. Conviene validar los centavos en `crea_aceptar`.
5. El cuerpo con forma de DEAL se manda a todos los tipos de invitación. El diseño pide un cuerpo por tipo. Conviene limitar «Aplicar» (y quizá «Salir») a DEAL hasta que una sonda selle los demás; SMART y PRICE_MATCHING probablemente piden `offer_id`.
6. La matriz 10 dice «acuse sin cuerpo → `enviada_sin_acuse`», pero el código toma todo 2xx como `aceptada`. S5 selló que el DELETE responde 200 con cuerpo vacío, así que el código sigue lo sellado. Falta documentar la diferencia; el cierre por observación lo confirma de todos modos.
7. `actor` se exige en el cuerpo de la API, pero no se guarda en `promo_accion`, así que se pierde para la auditoría.
8. El candado AST de POST/DELETE solo recorre `app/meli/`, no todo `app/`. El candado de importador sí protege la puerta.
9. Si la publicación sí se leyó pero la oferta ya no aparece, la acción queda efectiva sin fecha de cierre. Se corrige sola cuando la oferta reaparece.
10. `test_reversa_sin_datos_vuelve_atras` no evalúa la sonda después de la reversa. La verifiqué a mano: sin la tabla da `f`.
