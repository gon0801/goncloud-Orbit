# Encendido operativo AUTO-03: pausa por producto en `live` (2026-11-29 UTC)

- **Fecha de decisión y encendido autorizado:** 2026-11-29 UTC (`2026-11-28` local)
- **SHA desplegado en `goncloud`:** `d6601de134ff62f96df334e0897b41648706dd73` (sin cambios de código ni migraciones)
- **Decisión del dueño por mercado:**
  - **`amazon_mx`:** pasa de `shadow` (Práctica) a **`live` (En vivo)** con límites guardados **`100` clics / `$500 MXN`**.
  - **`amazon_us`:** pasa de `shadow` (Práctica) a **`live` (En vivo)** con límites guardados **`100` clics / `$40 USD`**.

---

## 1. Evidencia previa en producción (`goncloud`, solo lectura, `config_version 70`)

Tras **21 días** consecutivos de política `v3` (con guarda de venta reciente M4, `2026-11-08` → `2026-11-28`), simulación sobre ventana madura `[2026-09-30, 2026-10-30)` y verificación de ventana anterior `[2026-08-31, 2026-09-30)`:

| Mercado | Límites | Candidatos hoy | Anuncios | Gasto en ventana | Ventana anterior (`ventas_perdidas`) | Prácticas `shadow` abiertas antes |
|---|---|---:|---:|---:|---:|---:|
| `amazon_mx` | `100` clics / `$500 MXN` | `0` | `0` | `$0 MXN` | `$0 MXN` (`0` productos) | `0` |
| `amazon_us` | `100` clics / `$40 USD` | `1` (`product_id 356`, `NH-PERS-ITA-VBU-PLA`) | `9` | `$48.70 USD` (`103` clics) | `$0 USD` (`0` productos) | `50` |

- **Detalle `amazon_us`:**
  - `NH-PERS-ITA-VBU-PLA` (`B0B36NHWY5` / `B0CKB2413S`) acumuló tres meses seguidos sin ventas atribuidas (septiembre–noviembre: `$204.99 USD` y `357` clics, `0` compras; última venta en agosto).
  - La guarda M4 (`venta_reciente_producto`) protegió en vivo a `NH-BLA-BRO-COR-DOR` (`$53.88 / 148` clics madura, `$217.98 USD` ventas recientes) y `SET-ARR-22-PLA-SAN-COF-22-CHA-RED-PLA` (`$41.76 / 110` clics madura, `$187.67 USD` ventas recientes).
- **Detalle `amazon_mx`:** ningún producto cruza `100` clics y `$500 MXN` sin ventas en la ventana madura. El más cercano (`NH-EUR-VIN-M-REP-COR-DOR`, `product_id 265`) sumó `$328.73 MXN` (`74` clics) madura y `$667.12 MXN` recientes sin ventas.

---

## 2. Comandos aplicados (`orbit-app-1`, `python -m app.cli productos-modo`)

1. `config_version 71` (`amazon_mx`): `ads_producto_pausa_clics_amazon_mx = '100'`, `ads_producto_pausa_gasto_amazon_mx = '500'`.
2. `config_version 72` (`amazon_mx`): `ads_producto_pausa_amazon_mx`: `shadow` → `live` (`0` prácticas abiertas antes, `0` descartadas, `0` después).
3. `config_version 73` (`amazon_us`): `ads_producto_pausa_clics_amazon_us = '100'`, `ads_producto_pausa_gasto_amazon_us = '40'`.
4. `config_version 74` (`amazon_us`): `ads_producto_pausa_amazon_us`: `shadow` → `live` (`50` prácticas abiertas antes, **`50` descartadas** con motivo `encendido_pausa_producto`, **`0` después**).

---

## 3. Comprobación del modo guardado (`config_version 74`, `2026-11-29 03:22:25 UTC`)

- **`estado_pausa` (`pantalla_decisiones_producto`):**
  - `amazon_mx`: `modo = 'live'` (`"En vivo"`), `limites = 100 clics / 500 MXN`, `limites_guardados = true`.
  - `amazon_us`: `modo = 'live'` (`"En vivo"`), `limites = 100 clics / 40 USD`, `limites_guardados = true`.
- **Sonda `pausa_lista`:** `t|mx=live us=live`; `0` filas `shadow` abiertas de `product_ad` en `apply_queue` (`50` en `discarded` con `encendido_pausa_producto`).
- **Guardas intactas:** `ads_optimizer_mode = 'live'`, `ads_producto_meta_amazon_mx/us = 'live'`, `ads_pause_economica_amazon_mx/us = 'live'`, `ads_ubicacion_amazon_mx/us = 'shadow'`, `ads_propuestas_campana` ausente.
- **Salud HTTP:** `/health = 200`, `/salud = 200`.
- **Nota de despliegues:** `tools/despliegue/interruptores.env` conserva `shadow` por diseño (`desplegar.sh` solo converge claves que cambian entre `SHA_PREVIO` y `MOTOR_SHA` y bloquea `=live` en archivo), por lo que despliegues posteriores no apagan el modo `live` guardado por el dueño.
