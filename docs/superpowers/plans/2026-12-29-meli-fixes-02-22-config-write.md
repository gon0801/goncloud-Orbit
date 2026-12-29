# MELI FIXES 02 · Etapa 2 · Bloque 2.2: sacar las reglas de promociones y de MeLi Ads de `config_write.py`

Refactor que conserva el comportamiento. No cambia mensajes, etiquetas del label, orden de validación, esquema, modos ni pantallas. No escribe en ninguna plataforma.

- **Base medida:** `17158e23`. Antes de programar, confirmar las cifras sobre la base que quede tras la Etapa 1.
- **Orden:** el código de este bloque se integra después de que la Etapa 1 esté desplegada y comprobada.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Estado actual

- `app/config_write.py` tiene **1,009 líneas**. El límite es 900 y su techo en `tests/test_architecture.py` es 1019.
- Tres bloques de reglas de otros dominios viven dentro: permiso de escritura de promociones (`_valida_promos_escritura`, `_aplica_promos_escritura`, `modo_promos_escritura`), modo de MeLi Ads (`_aplica_meli_ads_modo`) y fusión del mapa `meli_campanas` (`_aplica_meli_campanas`).
- `app/meli_ads/modo.py` y `app/promos/acciones.py` importan `config_write` para escribir. Por eso las reglas **no** pueden mudarse a esos dos módulos: `config_write` las importaría y habría un ciclo.
- `PLATAFORMAS_PROMOS_ESCRITURA` (`config_write`) y `PLATAFORMAS_ESCRITURA` (`acciones.py`) son la misma tupla escrita dos veces.
- El único `INSERT INTO config_version` de `app/` y `tools/` es el de `config_write`. Ninguna prueba lo exige hoy.

## 2. Diseño (`architect`)

### Forma A (elegida): reglas puras en módulos hoja, `config_write` compone

```
app/config_rastro.py          antes(valor) -> str                       (texto del label)
app/meli_ads/modo_config.py   CLAVE_MELI_ADS_MODO, MODOS_MELI_ADS
                              aplica_modo_en_config(nuevo, cambios, modo: str | None) -> None
app/promos/modo_config.py     CLAVE_/MODOS_/PLATAFORMAS_PROMOS_ESCRITURA
                              valida_modo_en_config(valor: object) -> None
                              aplica_modo_en_config(nuevo, cambios, entrante) -> None
                              modo_promos_escritura(settings, plataforma) -> "off" | "live"
app/meli_ads/campanas.py      + aplica_mapa_en_config(nuevo, cambios, crudo) -> None

          meli_ads/modo.py ──────┐                    ┌────── promos/acciones.py
                                 ▼                    ▼
                           config_write.guarda_config  (único escritor)
                                 │
                                 ▼
             modo_config (meli_ads, promos) · campanas   (puros, sin base)
```

- **Dueño de las reglas:** cada dominio valida y fusiona su clave. Las reglas lanzan `ValueError` con el mismo texto de hoy.
- **Traducción a 422:** `config_write` convierte `ValueError` en `SettingsInvalido`, como ya hace con `pausa_economica.aplica_modo_en_config` y `presupuesto_io`.
- **Payload:** `proxima_config` y `guarda_config` conservan firma y kwargs. `guarda_config` no cambia una línea.
- **Único escritor de `config_version`:** `config_write`. Los módulos nuevos no importan `psycopg`.

En `proxima_config`, las tres llamadas quedan en el mismo orden bajo un solo `try`:

```python
try:
    modo_meli_ads.aplica_modo_en_config(nuevo, cambios, meli_ads_propuestas_modo)
    campanas_meli.aplica_mapa_en_config(nuevo, cambios, meli_campanas)
    modo_promos.aplica_modo_en_config(nuevo, cambios, promos_escritura)
except ValueError as exc:
    raise SettingsInvalido(str(exc)) from None
```

La validación de la resultante de `promos_escritura` pasa a ser la última línea del `try` de `_valida_resultante_config`. Corre en el mismo punto que hoy: después de los lectores del motor y antes de los del motor de precios.

### Forma B (descartada): escritor genérico que recibe ediciones del dominio

```
class Edicion(Protocol):
    def aplica(self, nuevo: dict, cambios: list[str]) -> None
    def valida_resultante(self, nuevo: Mapping) -> None

guarda_config(conn, *, platform, base_config_version_id, ahora, ediciones: Sequence[Edicion])
meli_ads/modo.py  -> guarda_config(..., ediciones=[CambioModoMeliAds(modo)])
promos/acciones.py -> guarda_config(..., ediciones=[CambioPromos(plataforma, modo)])
```

Se descarta:
- Cambia las firmas de `proxima_config` y `guarda_config` y las pruebas que las llaman.
- Hoy toda edición revalida `promos_escritura`. Con B haría falta un registro de validadores, o una clave corrupta dejaría de rechazar otras ediciones.
- Cualquier llamador podría escribir cualquier clave: se pierde el vocabulario cerrado.
- Para saber qué hace una edición habría que seguir objetos inyectados.

### Llamadores y pruebas

| Archivo | Cambio |
|---|---|
| `app/meli_ads/modo.py` | las constantes se importan de `meli_ads/modo_config` |
| `app/promos/acciones.py` | `modo_promos_escritura` y las plataformas se importan de `promos/modo_config`; se borra `PLATAFORMAS_ESCRITURA` |
| `app/ui.py` | importa `modo_promos_escritura` de `promos/modo_config`, arriba con los demás |
| `tests/test_meli_ads_modo.py` | **solo la línea de import.** Razón: las dos constantes públicas cambian de módulo y no se deja un reexport |
| `tests/test_architecture.py` | se saca `config_write.py` de `ALLOWLIST_TAMANO` y de `ALLOWLIST_TAMANO_TECHO`; se agrega `test_config_version_tiene_un_solo_escritor` |

No queda ningún reexport ni alias de las funciones movidas.

### Tamaño (medido en un prototipo desechable, con `ruff format`)

| Archivo | Antes | Después |
|---|---|---|
| `app/config_write.py` | 1009 | **899** |
| `app/meli_ads/campanas.py` | 779 | 795 |
| `app/meli_ads/modo_config.py` | — | ~28 |
| `app/promos/modo_config.py` | — | ~80 |
| `app/config_rastro.py` | — | ~8 |

Con 899 líneas la prueba auto-limpiante **exige** sacar la entrada: el techo efectivo baja de 1019 a 900. La fusión del mapa también se mueve porque sin ella el archivo seguiría sobre 900 (unas 920 líneas).

## 3. Matriz de fallos (`AGENTS.md`)

No hay llamadas HTTP en este bloque. Las fronteras son PostgreSQL y los límites entre módulos.

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Candados advisory (`config_version` y `meli-ads-modo`) | por transacción: la config es global y el modo de MeLi Ads no debe cruzarse con un ciclo | sin HTTP. Error o espera de base sube como hoy; no se agrega ni quita timeout | el ciclo de MeLi Ads sigue tomando `meli-ads-modo` en `ciclo.py`, que no se toca | orden `meli-ads-modo` → `config_version` intacto; el candado cae con la transacción | `lock_config_version`, `guarda_config` y `cambia_modo_meli_ads` idénticas (comparación de AST contra la base); `cambia_modo_promos` solo cambia el nombre de la tupla |
| Escritura en `config_version` (PG) | una fila por edición, global, append-only | permiso rechazado o error: la excepción sube y la transacción no confirma | sin config vigente: `ModoInvalido` / `ValueError` en los modos, como hoy | base obsoleta: `ConfigObsoleta`; reinicio antes del commit no deja fila | `test_cli_orbit07_activa_y_revierte_sin_tocar_pausa_ni_meta`, `test_endpoint_post_settings_guarda_fila_nueva_y_409_si_base_obsoleta`, `test_modo_es_durable_sin_autocommit`, `test_config_version_tiene_un_solo_escritor` |
| Reglas de `promos_escritura` | por plataforma dentro de la clave global; ausencia = `off` | valor vacío, `None` o no objeto: el lector da `off`; la edición inválida o una resultante corrupta rechaza con 422 | módulo puro. Si la config no se lee, `acciones` y `ui` fallan cerrado como hoy | `off` quita la llave; cambiar de `live` a `off` no toca ofertas en curso | `cambia_modo_promos` y `python -m app.promos modo` (`test_promociones01_p6_aplicar.py`), pruebas de Aplicar P6/P7 y arnés de paridad |
| Reglas del modo de MeLi Ads | global: un modo para el subsistema | modo ausente o basura: `modo_vigente` da `off`; valor fuera del vocabulario: 422 con el mismo texto | ciclo apagado o caído no afecta la edición | `shadow` → `live` sigue cerrando las propuestas `shadow` en la misma transacción | `cambia_modo_meli_ads` (`test_modo_vigente_y_cambio_shadow_a_live_cierra_como_obsoleta`), `test_proxima_config_valida_el_modo_de_meli_ads` |
| Fusión del mapa `meli_campanas` | global: los dos grupos juntos | incompleto o ilegible: 422 y no se escribe nada | el ciclo lee el mapa con `mapa_desde_settings`, sin cambios | mismo mapa = `EdicionVacia` | `cli.main(["meli-campanas-mapa", ...])` (`test_cli_meli_campanas_mapa_guarda_con_admin`), arnés de paridad |
| Traducción `ValueError` → `SettingsInvalido` | por edición | un rechazo sigue siendo 422 en `POST /settings` y exit 2 en los CLI, nunca 500 | primer error gana, en el mismo orden | sin estado | arnés de paridad: mismo tipo y texto, incluidos los casos con dos errores a la vez |
| Llamadores e imports | por módulo | un import roto falla al cargar y lo detienen las pruebas y `checklist.sh` | módulos hoja: no importan `config_write` ni `psycopg`, sin ciclo ni imports dentro de funciones | reinicio del contenedor carga el código nuevo completo | las pruebas existentes de la sección 4, sin cambiar lo que esperan |

## 4. PR, pruebas, despliegue y comprobación

**Un PR de código** con la tabla de llamadores. Sin migraciones, sin cambios de crontab.

**Coordinación de archivos:** toca `meli_ads/campanas.py` (también lo toca 2.1) y `promos/acciones.py` (también 2.3). No se programa ni se integra en paralelo con ellos sin rebase. 2.2 es el más chico, conviene que entre primero.

**Antes y después:**
- Rojo: con la entrada de `config_write.py` fuera de la allowlist y el código sin mover, `test_presupuesto_de_tamano_por_modulo` falla (1009 > 900). Verde tras el cambio. Ambas salidas van en el PR.
- `test_config_version_tiene_un_solo_escritor` es un candado: pasa antes y después, y se declara así.

**Paridad (misma entrada → misma salida):** un arnés temporal, sin commitear, ejecuta `proxima_config` y `modo_promos_escritura` en el árbol base y en el nuevo y compara tipo de resultado, config, lista de cambios, tipo de excepción y texto. Cubre cada modo, valores ajenos, vigente corrupta, `off` = quitar llave, mapa igual, distinto y roto, y dos errores a la vez. En el prototipo: 812 ediciones y 56 lecturas **idénticas**. El PR pega el conteo y el `diff` vacío.

**Pruebas locales:** `ORBIT_TEST_DSN=postgresql://orbit@127.0.0.1:55449/postgres`; `test_architecture`, `test_config_write`, `test_settings_escritura`, `test_meli_ads_*`, `test_promociones*`, `test_cycle_ubicacion`, `test_cycle_presupuesto`, `test_presupuesto_io`, `test_productos_meta`, `test_apply_producto`, `test_envios_ventana`, `test_arreglos05_i_cuotas`, `test_arreglos05_j_modos`, `test_pausa_economica_ciclo`, `test_api_dashboard`; `ruff check` y `ruff format --check`; CI en verde. Después, `graphify update .` si hay grafo.

En el prototipo (Windows, sobre `17158e23`) esas pruebas pasaron, con dos salvedades: `test_allowlist_de_tamano_auto_limpiante` falló hasta sacar la entrada, como se espera, y `test_productos_sin_clics_api_forma_y_422` falla igual en la base sin cambios (`assert [] == [1]`): es ajeno a este bloque.

**Pantallas:** no cambia nada visible. `orbit-verify` en `/promociones`, que lee el modo efectivo.

**Despliegue:** auditoría del conjunto según el encargo, y `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh` (`docs/DEPLOY.md`).

**Comprobación en producción, solo lectura:**
1. Antes de desplegar: guardar la config vigente (`SELECT id, settings`, rol de lectura), el `max(id)` y `count(*)` de `config_version`, y las respuestas de `/api/dashboard/cortes`, `/api/dashboard/precios`, resumen y `/promociones`.
2. Ejecutar el arnés de paridad dentro de `orbit-app-1` con la config vigente real como base. `proxima_config` es pura: no escribe.
3. Desplegar y repetir 1 y 2. El arnés debe salir idéntico; `config_version` no debe haber ganado filas por el despliegue; cada diferencia de pantalla se explica por datos que cambiaron entre las dos capturas.
4. No se cambia ningún modo para probar. El camino de escritura queda probado por las pruebas automatizadas.

**Notas P2 que no frenan:**
- `config_write.py` queda a 1 línea del límite. La siguiente regla nueva debe nacer en su módulo de dominio; el bloque de temporada es el siguiente candidato a salir, fuera de este alcance.
- `cambia_modo_promos` repite el vocabulario `("off", "live")`. Se deja como está.

## 5. Revisión independiente

Revisor: Claude Opus (`claude-code / opus`).

**Ronda 1** (sobre `9e1a8f36e6c777ae46ab1f1c8ffbdfa2438a0bbf`, corrida `b90ff4c7-8f7d-4e5d-87cd-7283273c2328`): **Aprobado, sin cambios requeridos** (0 P0/P1 abiertos). Confirmó que se conservan el orden y los mensajes de error, que no hay ciclos de importación, que `config_write.py` sigue como escritor único de `config_version` y que, con 899 líneas, sale de las dos listas de excepciones de `tests/test_architecture.py`.

- **Sugerencia opcional (P2, no bloquea):** al implementar el bloque, agregar los dos `modo_config.py` a una prueba de pureza (que no importen `psycopg` ni `config_write`).
- **Nota operativa:** a la sesión de Opus en Windows se le rechazó el permiso en `gh api` / `ao review submit`; el veredicto se tomó textual de su salida.
