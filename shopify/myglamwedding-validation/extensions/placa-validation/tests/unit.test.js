import { test } from 'vitest';
import assert from 'node:assert/strict';
import { cartValidationsGenerateRun } from '../src/cart_validations_generate_run.js';

const addon = (quantity, ref) => ({
  quantity,
  attribute: ref ? { key: '_placa', value: ref } : null,
  merchandise: {
    __typename: 'ProductVariant',
    id: 'gid://shopify/ProductVariant/1',
    product: { handle: 'personalizacion-placa', hasAnyTag: true },
  },
});

const main = (quantity, ref) => ({
  quantity,
  attribute: ref ? { key: '_placa', value: ref } : null,
  merchandise: {
    __typename: 'ProductVariant',
    id: 'gid://shopify/ProductVariant/2',
    product: { handle: 'estuche-caoba', hasAnyTag: false },
  },
});

const errorsFor = (lines) => cartValidationsGenerateRun({ cart: { lines } }).operations[0].validationAdd.errors;

test('acepta estuche y placa con el mismo código y cantidad', () => {
  assert.deepEqual(errorsFor([main(1, 'a'), addon(1, 'a')]), []);
});

test('acepta dos pares independientes', () => {
  assert.deepEqual(errorsFor([main(1, 'a'), addon(1, 'a'), main(1, 'b'), addon(1, 'b')]), []);
});

test('rechaza placa sin código', () => {
  assert.equal(errorsFor([addon(1, '')]).length, 1);
});

test('rechaza placa sin estuche', () => {
  assert.equal(errorsFor([addon(1, 'a')]).length, 1);
});

test('rechaza estuche con placa activada pero sin cargo', () => {
  assert.equal(errorsFor([main(1, 'a')]).length, 1);
});

test('rechaza dos estuches con un solo cargo', () => {
  assert.equal(errorsFor([main(1, 'a'), main(1, 'a'), addon(1, 'a')]).length, 1);
});

test('rechaza cantidades distintas dentro del par', () => {
  assert.equal(errorsFor([main(2, 'a'), addon(1, 'a')]).length, 1);
});

test('ignora productos sin personalización', () => {
  assert.deepEqual(errorsFor([main(1, '')]), []);
});
