# Revisión visual en producción — RESUMEN ADS 04 (2026-11-29 UTC)

- **Entorno verificado:** producción (`http://10.13.13.1:8010`, `goncloud`, SHA desplegado `d6601de1`).
- **Herramienta:** `agent-browser` (Chromium headless en sesión aislada), resoluciones **escritorio (`1440×900`)** y **móvil (`390×844`)**, cero errores de consola y cero desbordamiento horizontal (`scrollWidth == innerWidth`).

---

## 1. Capturas verificadas

| Captura | Ruta / viewport | Qué demuestra |
|---|---|---|
| [`resumen-escritorio.png`](resumen-escritorio.png) | `/` (`1440×900`) | Los siete bloques jerárquicos con datos reales (`29 oct – 27 nov`, 30 días, sin día en curso): filtros canal/periodo, 3 alertas en *Pendientes de revisión*, tarjeta de métricas y gráfica de tendencia (`Amazon MX` `$164,356.64` / `$25,892.25`, `15.75 %`, cobertura `30/30`), tabla *Canales* (`Amazon MX`, `Amazon US`, `Mercado Libre`), *Totales por moneda* (MXN cobertura incompleta con `—` en órdenes MeLi, USD cobertura completa) y 5 tablas plegables. |
| [`resumen-escritorio-filtro-mx-7d.png`](resumen-escritorio-filtro-mx-7d.png) | `/?canal=amazon_mx&periodo=7` tras clic y recarga (`1440×900`) | Filtros por canal (`Amazon MX`) y periodo (`7 días`, `21 nov – 27 nov`) conservados en la URL y en los controles tras recargar; cobertura `7/7 días`. |
| [`resumen-movil-390.png`](resumen-movil-390.png) | `/` (`390×844`) | `overflowX = false` (`390/390`), selector de canal en 2×2 sin scroll horizontal, tendencia antes de *Pendientes de revisión*, carrusel de cifras legible, totales MXN/USD apilados y tablas plegadas. |
| [`settings-escritorio.png`](settings-escritorio.png) y [`settings-movil-390.png`](settings-movil-390.png) | `/settings` (`1440×900` y `390×844`) | Campo *ACoS objetivo del Resumen (opcional, %)* visible para Amazon MX, Amazon US y Mercado Libre en escritorio y móvil (`overflowX = false`). |
| [`settings-acos-guardada.png`](settings-acos-guardada.png) y [`resumen-acos-guardada.png`](resumen-acos-guardada.png) | `/settings` y `/` (`config_version 75`) | Meta `25 %` guardada en Mercado Libre desde `/settings`; en `/` la fila *Mercado Libre* cambia a estado **Bien**, muestra `25.00 %` en *Meta ACoS* y el texto *"ACoS en 23.00 % cumple la meta configurada (25.00 %)"*. |
| [`settings-acos-borrada.png`](settings-acos-borrada.png) | `/settings` (`config_version 76`) | Campo de Mercado Libre vaciado y guardado; vuelve a `sin configurar` y `config_version 76` queda con settings idénticos a `config_version 74` (sin alterar ninguna otra clave). |

Con esto queda cerrada la revisión visual en producción de **RESUMEN ADS 04**.
