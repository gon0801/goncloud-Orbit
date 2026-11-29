# Consolidación de actas y sondas de la base integrada (2026-11-29 UTC)

- **Fecha de verificación (solo lectura en producción `goncloud`):** 2026-11-29 UTC
- **SHA desplegado:** `d6601de134ff62f96df334e0897b41648706dd73` (`config_version 76`)
- **Alcance:** acreditar con sondas reales de esquema, configuración, datos y comprobación en vivo las actas faltantes de **ARREGLOS 01**, **ARREGLOS 02**, **ARREGLOS 03**, **ORBIT 07**, **CLARIDAD 01** y **DISEÑOS 01** (sin cambios de código, sin migraciones nuevas y sin reejecutar implementaciones).

---

## 1. Sondas de migraciones en producción (`0081` → `0091`)

Todas las sondas `-- sonda-aplicada:` de las 11 migraciones de la base integrada se ejecutaron en solo lectura contra `ORBIT_DSN_READ` en `orbit-app-1` (`goncloud`) el `2026-11-29 UTC`:

| Migración | Entrega | Objeto / invariante verificado | Resultado |
|---|---|---|---|
| `0081_orbit07_proteccion_venta.sql` | **ORBIT 07** | `proteccion_venta_reciente`, grants (`app_decide`/`app_read`), 2 constraints, 3 triggers y `espera_proteccion` | **`True`** |
| `0082_claridad01_entidad_inerte.sql` | **CLARIDAD 01** | `v_entidad_inerte` usa ventana `ultimas_90d` | **`True`** |
| `0083_arreglos01_costos_sin_compuerta.sql` | **ARREGLOS 01** | `estimacion_escenario_referencias_coherentes()` sin `v_run_rows_skipped` | **`True`** |
| `0084_arreglos01_impulso_desarmado.sql` | **ARREGLOS 01** | `impulso_lectura` (`lectura_veredicto`) admite `'desarmado'` | **`True`** |
| `0085_arreglos01_ledger_reatribucion.sql` | **ARREGLOS 01** | función `ledger_solo_reatribuye()` instalada | **`True`** |
| `0086_arreglos02_cargos.sql` | **ARREGLOS 02** | `v_ledger_cargo` instalada y consumida por las 4 vistas (`v_target_margen_plataforma`, `v_margen_producto`, `v_economia_producto`, `v_margen_familia`) | **`True`** |
| `0087_arreglos03_devoluciones_meli.sql` | **ARREGLOS 03** | tabla `arreglos03_devoluciones_meli_ids` presente | **`True`** |
| `0088_arreglos03_ledger_original.sql` | **ARREGLOS 03** | `ledger_event` tiene `amount_original`, `amount_original_currency`, `fx_fecha` | **`True`** |
| `0089_arreglos03_reputacion_avisada.sql` | **ARREGLOS 03** | `reputation_alert.avisada_at` presente | **`True`** |
| `0090_arreglos03_error_cierra_por_observacion.sql` | **ARREGLOS 03** | `precio_cambio_error_code_solo_error` contempla `'confirmado'` | **`True`** |
| `0091_arreglos03_sin_precio_cap.sql` | **ARREGLOS 03** | `precio_cap_meli` ausente en `config_version` y `apply_cap_de_config` limpio | **`True`** |

**Resultado global:** **11/11 sondas en `True`**.

---

## 2. Evidencia consolidada por entrega

### A. ARREGLOS 01 (`3524b41b` → `976df4dc`, `ac539365`, `f53ad3f8`, `de895d18`)
- **Migraciones:** `0083`, `0084`, `0085` acreditadas en `True` arriba.
- **Evidencia por bloque ya versionada en `docs/evidencia/arreglos-01/`:**
  - Operativa y encendidos: `A/cola-26.txt`, `C/antes.txt` + `C/reversa.txt`, `U/antes.txt` + `U/encendido.txt` (activación de `economia_cambio_v2` en MX y US).
  - Diagnósticos, diferencias y pruebas: `B/`, `D/`, `H/`, `J/`, `L/`, `N/`, `O/`, `P/`, `Q/`, `R/`, `S/`, `T/`, `V/`, `X/`, `Z/`.

### B. ARREGLOS 02 (`dabfac13`, `9f0181f6`, `5b73e2ed`, `8d5a84c9`)
- **Migración `0086` (`v_ledger_cargo`):** acreditada en `True` en las 4 vistas de margen.
- **Acreditación productiva equivalente a D.4 (en reemplazo del script con referencias de 3 días vencidas el 16-nov):**
  - `docs/evidencia/arreglos-02/D/estimadas.sql` ejecutado hoy: `amazon_mx = 334` pedidos con `fee_estimate` (`0` con varios productos), `amazon_us = 109` (`0` con varios productos).
  - Contraste directo `ledger_event` vs `v_ledger_cargo` en producción:
    - `amazon_mx`: de `334` cargos `fee_estimate`, `v_ledger_cargo` excluye **`317`** duplicados por comisión real y conserva solo `17` aún pendientes.
    - `amazon_us`: de `109` cargos `fee_estimate`, `v_ledger_cargo` excluye **`105`** duplicados por comisión real y conserva solo `4` pendientes.
  - `v_target_margen_plataforma` vigente (`2026-08-16` → `2026-11-14`): `amazon_mx = 46.91 %` (ref. sin duplicado 13-nov: `45.50 %`), `amazon_us = 29.35 %` (ref. sin duplicado 13-nov: `28.99 %`), `meli = 36.07 %`.
- **Replay B/C:** `docs/evidencia/arreglos-02/B/replay.txt` y `docs/evidencia/arreglos-02/C/replay.txt` (`distintas 0`).

### C. ARREGLOS 03 (`819fe1ff`, 20 bloques y 5 migraciones)
- **Migraciones:** `0087`–`0091` acreditadas en `True` arriba.
- **Dos comprobaciones programadas del `2026-11-19 08:45 UTC` recuperadas verbatim desde `/mnt/data/appdata/orbit/recordatorios/`:**
  - **D-F (`dia-en-curso.out` / `dia-en-curso.txt`):** `t` — la copia de Mercado Libre Ads de las `08:15 UTC` guardó solo días cerrados en México (descarta el día en curso). Ver [`docs/evidencia/arreglos-03/D-F/resultado-19nov.txt`](../../arreglos-03/D-F/resultado-19nov.txt).
  - **D-I (`ventas-usd.out` / `ventas-usd.txt`):** `t` — el libro de las `08:15 UTC` guardó ventas de Amazon US con su importe original en dólares (`amount_original` / `USD`). Ver [`docs/evidencia/arreglos-03/D-I/resultado-19nov.txt`](../../arreglos-03/D-I/resultado-19nov.txt).

### D. ORBIT 07 (`7cf7c9ab`: M1, M2, M4, M5/M6; M3 omitido)
- **Migración `0081`:** acreditada en `True` arriba; `proteccion_venta_reciente` tiene `1` fila persistida en producción.
- **Configuración activa comprobada en `config_version 76`:**
  - `ads_proteccion_venta = 'proteccion_venta_v1'` (M1)
  - `ads_producto_economia_amazon_mx = 'producto_directo_v1'` y `ads_producto_economia_amazon_us = 'producto_directo_v1'` (M2)
  - `ads_bid_economia_amazon_mx = 'economia_cambio_v2'` y `ads_bid_economia_amazon_us = 'economia_cambio_v2'` (M5/M6, activado en ARREGLOS 01 U)
  - `ads_bid_recuperacion_amazon_mx = 'live'` y `ads_bid_recuperacion_amazon_us = 'live'`
  - M4 activo en política `v3` de `evaluacion_producto_ciclo` (comprobado en vivo en `docs/evidencia/auto-03/cierre-encendido-pausa-2026-11-29.md`).
- **Actas previas:** `docs/evidencia/orbit-07/cierre-2026-11-08.md`, `activacion-orbit07.md`, `estado.md` y carpetas `m0`–`m6`.

### E. CLARIDAD 01 (`c44bd995`, `4be5081c`, `0e5abaf0`)
- **Migración `0082`:** acreditada en `True` arriba; `v_entidad_inerte` sirve datos vigentes en producción (`amazon_mx = 241`, `amazon_us = 154`).
- **Recibos y evidencias consolidadas:** `docs/MANUAL.md` y `docs/evidencia/claridad-01/` (`B/`, `E/`, `F/`, `G/`, `J/`, `causas.md`, `inventario-formato.md`, `lector-esceptico.md`, `lector-novato.md`, `linea-base.json`, `linea-base-navegador.json`).

### F. DISEÑOS 01 (A `19c2c7b3`, B `f15ffc77`, C `c6cb744f`)
- **Comprobación productiva viva (A.4 `/decisiones`, B.4 `/salud`, C.3 `/contribucion`)** sobre `http://10.13.13.1:8010` con `curl` y `agent-browser` a `1440×900` y `390×844` (`2026-11-29 UTC`):

| Entrega / pantalla | Ruta HTML y API JSON | `data-pantalla` / `<h1>` | `1440×900` (`overflowX`) | `390×844` (`overflowX`) | Errores consola |
|---|---|---|---|---|---|
| **A.4** Decisiones | `/decisiones` (`200`) · `/api/dashboard/decisiones` (`200`) | `decisiones` · `Decisiones` | `false` (`1440/1440`) | `false` (`390/390`) | `none` |
| **B.4** Salud | `/salud` (`200`) · `/api/dashboard/salud` (`200`) | `salud` · `Salud` | `false` (`1440/1440`) | `false` (`390/390`) | `none` |
| **C.3** Contribución | `/contribucion` (`200`) · `/api/dashboard/contribucion` (`200`) | `contribucion` · `Contribución por campaña` | `false` (`1440/1440`) | `false` (`390/390`) | `none` |

- **Comparaciones históricas preservadas:** `docs/evidencia/disenos-01/{A,B,C}/comparacion.md` y capturas.

---

Con esta consolidación quedan cerradas todas las actas y sondas pendientes de la base integrada (**ARREGLOS 01/02/03, ORBIT 07, CLARIDAD 01 y DISEÑOS 01**).
