// @ts-check

const ADDON_HANDLE = 'personalizacion-placa';
const ERROR_MESSAGE = 'La placa necesita un estuche compatible y la misma cantidad de personalizaciones.';

function isAddon(line) {
  const product = line.merchandise.product;
  return product.handle === ADDON_HANDLE || product.hasAnyTag;
}

function pairId(line) {
  return line.attribute && line.attribute.value ? line.attribute.value.trim() : '';
}

export function cartValidationsGenerateRun(input) {
  const groups = new Map();
  const errors = [];

  for (const line of input.cart.lines) {
    const ref = pairId(line);
    if (!ref) {
      if (isAddon(line)) errors.push({ message: ERROR_MESSAGE, target: '$.cart' });
      continue;
    }

    const group = groups.get(ref) || { main: 0, addon: 0 };
    if (isAddon(line)) group.addon += line.quantity;
    else group.main += line.quantity;
    groups.set(ref, group);
  }

  for (const { main, addon } of groups.values()) {
    if (main !== addon) errors.push({ message: ERROR_MESSAGE, target: '$.cart' });
  }

  return {
    operations: [
      {
        validationAdd: {
          errors,
        },
      },
    ],
  };
}
