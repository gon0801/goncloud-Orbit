# Relevo de PROMOCIONES 01: Claude Fable 5.2, con contexto limpio

Lo pide la política de rondas: tras la ronda 3 de Gemini 4 Neon quedaron 2 P1 en la v2. El relevo tiene un tope de 2 rondas y ataca la premisa. Revisó solo la v2 (sección 8 y filas v2 de la sección 10) y los dos arreglos de la ronda 3.

## Ronda 1: CAMBIOS REQUERIDOS (1 P1)

**P1-1. Bloque 7: la premisa es falsa.** El diseño suponía que el `replace` de `purchasable_offer` borra lo que no se manda. De esa idea salían el armador con copia viva, `parse_float`, el candado compartido y el `GRANT`.

Evidencia:
- **Dos cambios reales del motor.** Los dos mandaron el mismo `replace` con solo `our_price`, y los dos SKUs conservan su `discounted_price` de 2024 (`listings_descuentos.out.txt`):
  - LQ-FV4D-DY2I: cambio 19, `aplicado=true`, 2026-10-17.
  - QM-UZYQ-YFA8: cambio 41, `aplicado=true`, 2026-10-31.
- **Guía de Amazon «Manage purchasable offer»:**
  - `replace` no borra lo omitido.
  - `merge` con `null` borra un sub-atributo.
  - Cada oferta se identifica por `marketplace_id`, `currency` y `audience`.
- **Modelo `listingsItems_2021-08-01.json`:** admite `add`, `replace`, `merge` y `delete`, y no permite parchar atributos anidados.

Consecuencia: la reversa diseñada, un `replace` sin la ventana, no quitaba el descuento. El candado y el `GRANT` sobraban.

Arreglo aplicado:
- Bloque 7 con `merge`, y `discounted_price: null` para salir.
- El motor no cambia.
- Sin GET vivo, sin candado y sin `GRANT`.
- `ventana_inicio` y `ventana_fin` en `promo_accion`.
- Aceptación por `_estado_aceptado`.
- Una ventana a la vez.
- Sonda de ida y vuelta.

El lead verificó la evidencia con su propio SELECT (`precio_cambio` 19 y 41, `aplicado=true`).

Los arreglos de la ronda 3: R3-2 (`promo_accion`) queda resuelto. R3-1 queda sin objeto con el `merge`.

Además dejó 8 P2, anotados en la sección 8 como «Notas P2 de la v2».

## Ronda 2: APROBADO, sin P0/P1

No quedan restos del armador viejo. El cuerpo pasa `_exigir_cuerpo_serializable`, y la reversa existe antes de encender (Regla 7). El motor queda intacto.

Dejó 5 notas menores, incorporadas en la v6:
- dos clics el mismo día;
- paso 3 de la sonda (el `replace` del motor con una ventana futura puesta);
- Listings de más de 36 h;
- «Salir» quita todas las ventanas;
- dónde se capturan precio, inicio y fin en la pantalla.
