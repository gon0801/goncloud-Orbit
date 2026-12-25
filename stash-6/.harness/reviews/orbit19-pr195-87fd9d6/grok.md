**APPROVE**

No hay hallazgos bloqueantes (P1) en el SHA revisado. El contrato de fase B se cumple: publicaciones validas siguen seleccionables sin margen maduro, y el comparador no convierte ausencia en cero.

## Alcance y SHA

- **PR:** 195 / ORBIT19 fase B (correccion)
- **HEAD:** `87fd9d6511c1e49b91d95b9a670e328d79472420`
- **Base:** `58576e4a26eb698df733d79ed49ffa7ad6ed6c37`
- **Diff:** `git diff 58576e4a..87fd9d65` (4 commits)
- **Revisado:** `app/ads/reports.py`, `app/evaluacion_catalogo.py`, `app/fabrica_web.py`, `app/disponibilidad.py`, `app/static/js/fabrica.js` y tests asociados
- **Fuera de alcance (no revisados):** briefs historicos y artefactos `.saikit/` de FABRICA 01 que entraron al PR
- **CI:** no repetida; se toma como dada la corrida 34170324515 sobre este SHA (1571 passed / 1 skip / 2 warnings; Ruff y pre-commit verdes)

## Lo que si queda alineado al contrato

- **Seleccion:** `catalogo()` sigue marcando `elegible` solo con ASIN+SKU; margen null/0/negativo es aviso, no candado (`app/fabrica_web.py:164`).
- **Ingesta Ads:** suma por `(asin, sku, fecha)`; None envenena la metrica; reobservaciones se colapsan a la mas reciente; `same_sku > total`, metrica no numerica y fila vacia envenenan la clave en ambos ordenes del gzip.
- **Moneda Ads:** `fp.MONEDA_POR_PLATAFORMA` (US→USD) independiente del ledger; economia conserva la suya.
- **Stock:** FBA=0 y FBM=NULL ya no es `cero`; `cero` exige todas las fuentes observadas en 0 no-NULL.
- **Comparador:** objetivo manual del form; derivado vigente del preview v2; al invalidar el preview deja de viajar el derivado; ficha declara ventana/cobertura/frescura y “Varia por publicacion” si no hay valor unico.
- **Etiquetas:** sin `por_probar`; gasto 0 observado ≠ ausencia; ninguna etiqueta bloquea seleccion.

## Hallazgos

### P1

Ninguno.

### P2

**`app/static/js/fabrica.js:448` — fallo viejo en vuelo borra el payload vigente**

El exito de `/evaluacion` esta versionado (`441-442`), el `catch` no. `comparadorDatos = null` corre aunque `version !== versionComparador`.

Escenario: hay preview (objetivo derivado). El dueno cambia presupuesto u origen → este PR agenda un `cargarComparador` a 400 ms **y** dispara otro (input/change). La consulta nueva (version N+1) pinta la tabla. La vieja (N) luego falla (503/red) y deja `comparadorDatos = null` sin re-render. El status sigue diciendo “N publicaciones”. Al cambiar el filtro, `renderComparador()` vacia el panel (`343-344`) y parece que no hay datos.

Este PR agranda la ventana: debounce de invalidacion (`122-132`) + debounce de ACoS (`717-720`) + change de origen (`721-724`).

Sugerencia minima:

```javascript
} catch (error) {
  if (version !== versionComparador) return;
  comparadorDatos = null;
  estado("comparador-estado", error.message, true);
}
```

El test nuevo de JS no cubre dos `fetch` solapados con fallo del mas viejo.

No es bloqueante: no inventa ceros, no escribe, no deshabilita seleccion. Es carrera, no el camino feliz.

### P3

**`app/static/js/fabrica.js:122-132` y `717-724` — dos timers independientes**

Con preview vigente, un cambio de objetivo dispara `invalidar` (timer A) y el listener propio (timer B). Dos GET, flicker al hacer `replaceChildren` en `431`. No cambia etiquetas si ambas responden; si agranda el P2.

Sugerencia: un solo debounce hacia `cargarComparador`.

## Incertidumbres / limitaciones

- Stock sigue carga manual declarada; no se verifico un snapshot vivo aqui.
- Featured Offer sigue **Sin verificar** (ampliacion abierta; no bloquea).
- Este PR **no** esta integrado ni desplegado: no es cierre productivo. La sonda de gasto sigue diferida.
- Clave envenenada en un gzip no se persiste: el comparador la ve como **Sin datos**, no como subtotal parcial etiquetado. Es fail-closed (no publicar parcial como completo); 0.4 habla de marcar parciales. Tradeoff ya cerrado, no se pide otro diseno.
- CI/pytest/lint no se reejecutaron en esta revision.
