# Mapa de verificacion de Orbit

Este directorio es la fuente mantenida del comportamiento que un usuario ve en el dashboard. Lee el indice, luego el archivo de la feature. No conduzcas produccion (`10.13.13.1:8010`).

## Precondiciones baseline

- Instancia levantada por `.cursor/skills/verify-orbit/helpers/orbit-verify launch` en `http://127.0.0.1:<puerto>` (default 18010).
- Base desechable `orbit_verify_<run_id>` sembrada: campana `Campana A` (amazon_us, ENABLED), metrica D-15 cost `12.3400` / revenue `45.6700` USD, goal de plataforma 25% (`goal_plataforma`), ciclo `live`/`done` con `target_acos_ciclo=25%` para `Campana A`, ciclo `shadow`/`done` con decision bid y corte `pending_veto` con search_term `zapato blanco`, y `Campana B` (amazon_us, ENABLED, con actividad 30d pero sin freeze en `target_acos_ciclo` → `target_efectivo: null` / `sin target`).
- `orbit-verify doctor` en verde (proceso uvicorn `app.main:app`, puerto nuestro, `/health` ok, `GET /` con `data-pantalla="resumen"`).
- Nunca conduzcas una instancia que este run no haya lanzado.

## Convenciones

- Parte siempre de `GET /` (Resumen) salvo que la feature diga otra cosa.
- Handles estables: `data-pantalla`, `href` del nav, `aria-current="page"`, ids de canvas, `data-vetar` / `data-veto`, `#btn-tema`.
- Comandos literales. El harness es curl (y `orbit-verify drive-*` para cada pantalla).
- Tras una mutacion habria que restaurar la semilla. El baseline de este mapa es de lectura: no POSTees veto.
- Cleanup no borra `.cursor/skills/verify-orbit/evidence/<run_id>/`.

## Prueba y skips

- Captura la accion y el estado resultante, no solo la pantalla final.
- Prueba UI: HTML con `data-pantalla` + screenshot si hay canvas.
- Prueba de lado: `GET /api/dashboard/<recurso>` debe coincidir con lo visible.
- Anota feature id y entry point en cada artefacto.
- Un camino inalcanzable se reporta con el comando intentado y la precondicion que falto. No lo des por verificado por otro path.

## Features

- [Resumen](./resumen.md) — series spend/revenue/ACoS por plataforma.
- [Campanas](./campanas.md) — tabla 30d, target efectivo/procedencia, filtros GET y sort por headers.
- [Decisiones](./decisiones.md) — pagina numerada de entidades que decidieron.
- [Salud](./salud.md) — ultimo ciclo, historico 14d, skips y quota.
- [Contribucion](./contribucion.md) — rango pre-cargos por campana (90d maduros).
- [Propuestas](./cortes.md) — cola de decisiones pendientes (lectura). El POST Rechazar queda fuera del baseline.
- [Inertes](./inertes.md) — hojas sin trafico 14d (lectura). La semilla baseline llega vacia.
- [Crear campanas](./fabrica.md) — formulario de un grupo de cinco campanas (`/campanas/nuevas`). POST crear/acciones de escritura queda fuera del baseline.
- [Settings](./settings.md) — cascada de targets, confianzas, motores de bids/precios, caps y goals (lectura). POST de escritura queda fuera del baseline.

Ademas de estas 9 pantallas con ficha y `drive-*` en `orbit-verify`, el sidebar (`app/templates/base.html`) y `app/ui.py` exponen las vistas operativas de **Decidir** (`/gasto-sin-venta`, `/busquedas-sin-venta`, `/keywords-danadas`, `/ruido`, `/donde-poner-el-dinero`, `/productos-sin-clics`) y **Catalogo** (`/reputacion`, `/precios`, `/familias`).
