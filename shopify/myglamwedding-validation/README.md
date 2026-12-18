# Validación de placa The Glam Wedding

Función Shopify `cart.validations.generate.run` para impedir que una placa se compre sin estuche o con cantidades distintas dentro de un par.

## Regla

- La placa se identifica por `personalizacion-placa` o el tag `addon-placa`.
- Estuche y placa se agrupan por el atributo `_placa`.
- Placa sin `_placa`: error.
- Estuche con `_placa` pero sin cargo: error.
- Cargos y estuches con cantidades distintas: error.
- Pares independientes con cantidades iguales: permitido.

El error devuelto apunta a `$.cart` y bloquea checkout normal y acelerado cuando la función está activa.

## Pruebas

```bash
npm install
npm test
```

Resultado actual: 12 pruebas, 8 unitarias y 4 de integración con el runner oficial de Shopify. La configuración `shopify.app.toml` usada por la integración se crea solo durante la prueba y se elimina al terminar; no es una credencial ni una configuración de despliegue.

## Activación posterior, fuera de este PR

Este módulo todavía no está activo ni desplegado. Para activarlo se necesita:

1. Una app real registrada y sus credenciales, no incluidas aquí.
2. Confirmar que la tienda sea elegible para Shopify Functions con apps personalizadas. Shopify exige Shopify Plus para apps personalizadas con Functions; otras tiendas pueden usar apps públicas compatibles según su plan.
3. Desplegar la función y crear la validación con `blockOnFailure: true` para que un fallo de ejecución no deje pasar una placa huérfana.
4. Probar un carrito real con estuche + placa, placa huérfana y acceso directo a `/checkout` antes de autorizar la publicación del tema.

La validación visual del tema sigue siendo necesaria para explicar el problema al comprador, pero no sustituye esta validación en servidor.

Referencias oficiales:

- https://shopify.dev/docs/api/functions/latest/cart-and-checkout-validation
- https://shopify.dev/docs/apps/build/functions/monitoring-and-errors
