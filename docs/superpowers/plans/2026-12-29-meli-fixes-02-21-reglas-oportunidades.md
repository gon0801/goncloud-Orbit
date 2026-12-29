# MELI FIXES 02 · Etapa 2 · Bloque 2.1: reglas de oportunidades de MeLi Ads en un solo lugar

Refactor que conserva el comportamiento. No cambia umbrales, motivos, textos, orden de las propuestas, JSON guardado, esquema, modos ni pantallas. No escribe en ninguna plataforma.

- **Base medida:** `b821dbf1` (`master` con la Etapa 1 integrada). El encargo de este plan cita `54409289`, que no existe en ningún ref del repositorio tras `git fetch`.
- **Línea base de pruebas:** `test_meli_ads_{politica,campanas,fixes01b,fixes02,ciclo,ui,ui_campanas}` y `test_architecture`: 255 pasadas, 2 omitidas.
- **Orden:** el código se integra después de que la Etapa 1 esté desplegada y comprobada.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Estado actual

Hay ocho reglas, una por `(tipo, nivel)`: `subir_presupuesto/campaign`, `pausar_fuga_30d/item`, `ajustar_acos_margen/item`, `ajustar_acos_margen/campaign`, `incluir_publicacion/item`, `mover_campana/item`, `iniciar_prueba/item` y `terminar_prueba/item`.

| Fase | Dónde vive hoy |
|---|---|
| Apertura | `politica.py` (presupuesto, fuga, dos de ACoS), `campanas.py` (inclusión, movimiento), `pruebas.py` (dos de prueba) |
| Condición para seguir abierta | `politica._condicion_sigue` |
| Cierre | `campanas_cierre.py` (`aplicada` y `observa_cierre`) |
| Refresco | `refresco.py` (434 líneas): vuelve a sumar gasto, ventas, ACoS, margen y días topados de cada tipo |
| Texto en `/cortes` | `lectura._texto_propuesta` |

Síntomas medibles:

- Cambiar una regla obliga a tocar de tres a cinco archivos. Las fallas 1.2 y 1.3 fueron dos fases que calculaban distinto.
- Cuatro imports dentro de funciones para romper ciclos (`politica.py:967`, `campanas.py:628,702,765`) y tres bloques `TYPE_CHECKING` contra `politica`.
- `politica.py` tiene 1007 líneas y está en la lista de excepciones de tamaño (techo 1010).

## 2. Diseño (`architect`)

### Forma A (elegida): un módulo por tipo y un registro

```
app/meli_ads/
  tipos.py        datos puros: MetricaDia, Campana, Anuncio, Entrada, PropuestaAbierta,
                  CierreReciente, PropuestaNueva, RefrescoAbierta, Cierre, Observacion,
                  Mapa, Destino, PruebaHistorial, EvaluacionTerminar, Requisitos, Bloqueo, Evaluacion
  metricas.py     observados, suma, acos, ventas_30d, margen_ponderado_ventas,
                  anuncio_de, campana_de, nombre_campana (None), etiqueta_campana (id o "?")
  campanas.py     mapa, requisitos, destino_de, cooldown, anti-ping-pong (sin aperturas)
  pruebas.py      gasto de referencia, cupo, inicios, protegidas, evalua_terminar (sin textos)
  reglas/
    __init__.py   REGLAS: Mapping[(tipo, nivel), Regla]
    base.py       Regla, Previo, Pedido, Tarjeta, formatos ("sin dato actual"), armar
    destino.py    cierre por destino que comparten inclusión, movimiento e inicio de prueba
    presupuesto.py  fuga.py  acos_anuncio.py  acos_campana.py
    inclusion.py  movimiento.py  prueba_inicio.py  prueba_fin.py
  aperturas.py    orden de apertura y cupos de campaña (lo que hoy es campanas.reglas)
  politica.py     evaluar_meli_ads, detectar_cierres, ganadoras, medición 14d, freeze
  refresco.py     SE BORRA
  campanas_cierre.py  SE BORRA
```

Dependencias en un solo sentido; cada módulo importa solo a los anteriores: `acos` → `tipos` → `metricas` → `campanas` → `pruebas` → `reglas` → `aperturas` → `politica`. `lectura` y `ciclo` importan en la cabecera. No queda ningún import dentro de una función por ciclo ni bloque `TYPE_CHECKING` en el paquete. (`ingesta.py:568` difiere el cliente HTTP, no un ciclo de tipos: queda fuera.)

```python
@dataclass(frozen=True)
class Previo:            # se calcula una vez por Entrada recibida
    en_prueba: frozenset[str] | None
    gasto_referencia: Decimal | None

@dataclass(frozen=True)
class Pedido:            # apertura: del Destino de hoy. refresco: de valores_sugeridos
    campaign_id: str | None
    grupo: str | None

@dataclass(frozen=True)
class Regla(Generic[M]):
    mide:     Callable[[Entrada, str, Pedido | None, Previo], M]
    evalua:   Callable[[Entrada, M], str | None]        # decide: motivo; None = cumple
    abre:     Callable[[Entrada, M], PropuestaNueva]    # presenta al abrir
    refresca: Callable[[Entrada, M], Tarjeta]           # presenta cada ciclo
    cierra:   Callable[[Entrada, PropuestaAbierta, Previo], Observacion | None]   # aplicada / obsoleta
    frase:    Callable[[Mapping[str, Any], str], str]   # (contexto, accion_humana) -> /cortes
```

`mide` acepta una entidad ausente de la foto y devuelve la medida con `None`, porque el refresco la necesita así. Es el único lugar donde se suma gasto, ventas, clics, margen o días topados de ese tipo.

Ejemplo (`reglas/presupuesto.py`):

```python
@dataclass(frozen=True)
class Medida:
    entidad_id: str
    campana: Campana | None
    observados: tuple[MetricaDia, ...]
    cost: Decimal | None
    ventas: Decimal | None
    acos: Decimal | None
    margen: Decimal | None        # ponderado, crudo
    cobertura: Decimal
    topados: int | None           # None sin presupuesto o sin días
    nuevo: Decimal | None         # budget * 1.2 a entero MXN

def evalua(entrada, m) -> str | None   # la escalera de _subir_presupuesto, en el mismo orden
def abre(entrada, m) -> PropuestaNueva
def refresca(entrada, m) -> Tarjeta
def cierra(entrada, abierta, previo) -> Observacion | None
REGLA = Regla(mide, evalua, abre, refresca, cierra, frase_por_omision)
```

Lo que queda fuera del registro, a propósito:

- **Guardas del ciclo** (`abierta`, `cooldown`, `movido_recientemente`, cupos). Los cuatro tipos simples callan ante abierta o cooldown; los de campaña escriben el motivo, y en distinto orden respecto de `destino.motivo` e historial. Se quedan en `aperturas.py` y `politica.py`, sin unificar, para no mover la precedencia.
- **`acos.py`** sigue siendo el único cálculo de acción y ACoS objetivo (1.2 y 1.3).
- **`lectura._acos_sugerido`** se queda: lo usa un solo tipo y ya delega en `acos.py`.

### Forma B (descartada): se agrupa por fase y solo se comparten las medidas

```
app/meli_ads/medidas.py   @dataclass MedidaPresupuesto, MedidaFuga, ... + mide_*()
politica.py / campanas.py / pruebas.py   decide_*(medida) y abre_*(medida)
refresco.py                              presenta_*(medida)
campanas_cierre.py                       aplicada_*(...)
```

Se descarta: elimina las sumas repetidas y es un diff menor, pero entender o cambiar un tipo sigue pidiendo saltar entre cuatro archivos, `refresco.py` queda en unas 300 líneas (el encargo pide borrar casi todo) y agrega `medidas.py` como otra capa.

### Lo que apertura y refresco muestran distinto hoy (se conserva)

"Misma medida y mismo texto" significa: una sola medida y un solo módulo dueño de las frases, con título y acción compartidos. Estas diferencias son visibles o quedan guardadas, así que `abre` y `refresca` las mantienen:

| Punto | Apertura | Refresco |
|---|---|---|
| `resumen` | explica por qué se abrió | datos de hoy |
| `dinero_en_juego` | presupuesto: entero; fuga: gasto sin redondear | cuantizado a 4 decimales (`armar`) |
| Margen de campaña | crudo, tras sus guardas | `None` si no hay margen disponible, ventas o cobertura de 80 % |
| Nombre de campaña ausente | `etiqueta_campana` (id o `?`) | `nombre_campana` → «sin dato actual» o sin frase de destino |
| `contexto` | claves propias por tipo | suma `budget`, `acos_30d`, `margen_pct` y otras |
| `cobertura_ventas` sin ventas | `"0"` | `None` |
| Números del contexto de prueba | `format(x, "f")` | `str(x)` |
| `contribucion_mxn` de prueba | siempre | `None` sin margen o sin anuncio |
| Clics de prueba sin filas | `evalua_terminar` suma 0 | «sin dato actual» |

Unificar los dos `resumen` cambiaría lo que ve el dueño el primer día. No entra en este bloque; si se quiere, es un cambio aparte.

### Contratos que no cambian

- `evaluar_meli_ads(entrada)`, `detectar_cierres(entrada)`, `medir_resultado_14d`, `entrada_como_json`, `evaluacion_como_json` y `leer_propuestas_meli` conservan firma y JSON.
- **Orden de `propuestas`** (define los `id` y con ello el orden de `/cortes`): presupuesto por campaña; fuga y ACoS de anuncio intercalados por anuncio; campaña (movimientos, inclusiones por impacto, pruebas por contribución, fin de prueba); ACoS de campaña.
- **Precedencia de motivos:** cada `evalua` es la escalera actual, con los rechazos comprobados antes que los indeterminados. Las claves de `motivos` no cambian, incluida `ajustar_acos_margen_campana:`.
- **Foto inmutable:** `snapshot_antes` y `valores_sugeridos` solo los produce `abre`; `refresca` los lee y nunca los reescribe.
- `politica` declara en `__all__` los tipos que las pruebas ya importan de ella, para que ninguna prueba de comportamiento cambie.
- La rama `tope_abiertas` dentro de `incluir_publicacion` no se alcanza (todos los llamadores pasan 0). Al mover la regla se quita el parámetro; el cupo lo sigue aplicando `aplica_cupo_inclusion` con el mismo motivo.

## 3. Migración, un tipo a la vez

Un PR de código, un commit por unidad. Cada commit termina con las pruebas de la línea base en verde y el arnés de la sección 4 sin diferencias.

1. `tipos.py` y `metricas.py`: solo mover. Desaparecen los `TYPE_CHECKING`.
2. `aperturas.py`: sale la orquestación de `campanas.py`. Desaparecen los imports diferidos de `pruebas`.
3. `reglas/base.py`, `REGLAS` y **presupuesto**. Mientras dure la migración, `politica` consulta `REGLAS` y cae al código viejo para los tipos no migrados.
4. **Fuga.**
5. **ACoS de anuncio.**
6. **ACoS de campaña.**
7. **Inclusión** (con y sin mapa) y `reglas/destino.py`.
8. **Movimiento.**
9. **Inicio de prueba.**
10. **Fin de prueba.** Se borran `refresco.py`, `campanas_cierre.py`, el puente de la unidad 3 y `lectura._texto_propuesta` (cada unidad ya se llevó su `frase`).
11. Candados en `tests/test_architecture.py`: la pureza cubre por `rglob` todo `app/meli_ads` salvo `ciclo`, `ingesta`, `fuente`, `lectura`, `modo` y `descarte`; prueba nueva que prohíbe imports del paquete `app.meli_ads` dentro de funciones; `politica.py` sale de `ALLOWLIST_TAMANO` y de su techo.

Cada unidad borra el código viejo del tipo en el mismo commit: nunca hay dos copias vivas de una regla. La suma de líneas de `app/meli_ads` no puede crecer; el PR muestra la medición antes y después.

**Coordinación:** 2.2 agrega `aplica_mapa_en_config` a `campanas.py`. Entra primero y este bloque se rebasa. 2.4 toca `ingesta.py`, que aquí no se edita.

## 4. Matriz de fallos, pruebas y despliegue

No hay llamadas HTTP en este bloque: `reglas`, `aperturas` y `politica` son puros. La lectura de PostgreSQL (`ciclo.py`) solo cambia imports.

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Evaluación y precedencia de motivos | por entidad (campaña o publicación), porque cada regla decide sobre una; los cupos de inclusión y prueba, por ciclo | sin HTTP. Dato `None` da motivo indeterminado, nunca cero; un rechazo comprobado gana. Un 401/403 o 429 solo ocurre en la ingesta, y sin corrida `ok` el ciclo se abstiene | margen, catálogo, ledger, mapa o historial no disponibles: mismo motivo que hoy, sin abrir | el motor no lee reloj; `fecha_corte` entra en `Entrada`; repetir da el mismo resultado | `evaluar_meli_ads`: `test_rechazo_definitivo_gana_sobre_dato_faltante`, `test_semana_incompleta_no_caduca_una_propuesta_abierta`, arnés |
| Apertura contra refresco con dato faltante | por propuesta abierta | entidad ausente o sin filas: `mide` devuelve `None` y la tarjeta dice «sin dato actual»; no se recicla el número de apertura | historial ilegible: la fuga y las pruebas se abstienen; su refresco sigue mostrando lo que haya | la abierta nueva muestra el texto de apertura hasta el ciclo siguiente, como hoy | `evaluar_meli_ads`: `test_refresca_los_siete_tipos_y_sin_fuentes_dice_sin_dato_actual`; `ejecutar_ciclo_meli_ads` y `GET /cortes`: `test_dato_faltante_no_recicla_el_numero_de_apertura` |
| Cierre `aplicada_observada` contra `obsoleta` | por propuesta abierta; primero el efecto observado, después la condición | indeterminado (`MOTIVOS_INDETERMINADOS`, estado nulo) conserva la abierta; nunca caduca por dato ausente | mapa ilegible: no se cierra nada de destino; historial ilegible: nada de prueba; sin mapa configurado, `terminar_prueba`, `mover_campana` e `iniciar_prueba` solo cierran (`obsoleta` / `anuncio_ausente`) si el anuncio falta de la foto | cooldown y anti-ping-pong usan `fecha_corte + 1`; los cierres del ciclo protegen aperturas del mismo ciclo (`Previo` se calcula sobre la `Entrada` de cada pasada) | `test_cierres_observan_el_efecto_y_no_caducan_por_dato_ausente`, `test_segunda_deteccion_bloquea_inclusion_por_anti_ping_pong`, `test_prueba_iniciada_en_el_ciclo_protege_de_la_fuga`, `test_terminar_prueba_se_cierra_con_cualquier_estado_retirado` |
| Modos `shadow` y `live` | global: el ciclo entero corre en un modo | modo ausente o basura: `off`, no escribe nada | ciclo apagado: `/cortes` muestra lo último guardado | ninguna regla lee `entrada.modo`; abiertas, cierres e historial llegan ya filtrados por modo desde `ciclo.py`, sin cambios en SQL ni candado | `test_ciclo_off_y_sin_ingesta_no_escriben_nada`, `test_ciclo_solo_cuenta_pruebas_del_modo_vigente`, `test_cambia_modo_shadow_a_live_cierra_un_mover_abierto` |
| Transición con evaluaciones previas al despliegue | por propuesta: `ultimo_mostrado` sale de la última evaluación del modo | refresco sin `accion` o sin clave: lo resuelve `acos.mostrado_en_refresco`, sin cambios; sin refresco, vale la apertura | evaluación previa ilegible: el ciclo falla y la transacción no escribe, como hoy | las abiertas existentes se cierran y refrescan con el código nuevo; reinicio a mitad de ciclo: rollback de la única transacción. Revertir el PR es seguro porque el JSON guardado no cambia | `test_objetivo_viejo_mayor_o_igual_al_configurado_no_se_muestra_ni_cierra`, `test_refresco_viejo_sin_ventas_se_toma_como_pausar`, `test_refresco_viejo_con_ventas_se_toma_como_configurar`, replay de producción |
| Proyección en `lectura.py`, `/cortes` y `/api/dashboard/chrome` | por tarjeta; el aviso de campaña pausada, por campaña destino | fuera de `live` no consulta tablas `meli_ads_*`; error de SQL o de proyección: `disponible=False` y HTTP 200 con Amazon intacto | tipo sin entrada en `REGLAS`: `frase` cae a `accion_humana`, como hoy | filas viejas se pintan igual: `frase` solo lee el contexto guardado | `GET /cortes` y `leer_propuestas_meli`: `test_lectura_nombra_la_campana_en_cada_tipo_de_propuesta`, `test_texto_degrada_sin_inventar_campana_ni_clics`, `test_error_sql_real_deja_cortes_y_chrome_en_200_con_amazon_intacto` |

### Verificación de paridad (misma entrada → misma salida)

Arnés temporal en `.tmp-ao/`, sin commitear. Carga el árbol base y el nuevo, pasa la misma entrada por los dos y compara.

1. **Entradas de las pruebas:** se capturan las `Entrada` que la suite MeLi Ads construye.
2. **Entradas reales:** `meli_ads_evaluacion.entrada` de producción, leídas con `lee_prod.sh` (solo lectura). No se suben al repo ni al PR.
3. **Variantes:** sobre 1 y 2 se apagan margen, catálogo, ledger, historial y mapa (ausente e ilegible), y las propuestas de una evaluación vuelven como abiertas, para ejercitar refresco y cierre.
4. **Comparación:** `evaluacion_como_json` completo (incluido el orden de `propuestas` y `cierres`) y `entrada_como_json`. Para `/cortes`, el diccionario de `leer_propuestas_meli` y el HTML de `GET /cortes` sobre la misma base sembrada.
5. **Cobertura:** el arnés lista qué `(tipo, nivel)`, motivos y cierres ejercitó. Lo que no aparezca se cubre con una entrada sintética antes de dar la paridad por buena.

El PR pega el conteo de entradas, la cobertura y el `diff` vacío.

**Antes y después:** al aplicar sobre el árbol base los candados de la unidad 11 (`politica.py` sin excepción de tamaño y sin imports diferidos), `test_architecture` falla; tras el cambio pasa. Las dos salidas van en el PR. Las pruebas de comportamiento pasan sin cambiar lo que esperan; en `test_architecture` solo cambian los candados de la unidad 11, porque dos archivos dejan de existir.

**Pruebas locales:** las de la línea base más `test_meli_ads_modo`, `test_config_write`, `test_api_dashboard`; `ruff check`, `ruff format --check`; CI en verde. `graphify update .` si hay grafo.

**Pantallas:** no cambia nada visible. `orbit-verify` en `/cortes`; la ficha no cambia.

**Despliegue:** auditoría del conjunto según el encargo, `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh`. Sin migraciones ni crontab.

**Comprobación en producción, solo lectura:**

1. Antes de desplegar: guardar la respuesta de `/cortes` y `/api/dashboard/chrome` y el `max(id)` de `meli_ads_evaluacion`.
2. Desplegar y repetir. Con la misma evaluación guardada, `/cortes` sale igual.
3. Tras el siguiente ciclo programado: pasar su `entrada` guardada por el código base (arnés local) y comparar con su `resultado`. Debe ser idéntico. No se dispara un ciclo a mano ni se cambia el modo. Las reglas sin caso vivo se declaran así.

## 5. Revisión independiente

Revisor: Claude Opus (`claude-code / opus`).

**Ronda 1** (sobre `884dde45700bafaed5e180544550fdedf86131ad`, corrida `f6824189-a393-4c18-8554-afd95fbab6e6`): **Aprobado, sin P0/P1**. El plan puede pasar a código; cubre las ocho reglas, conserva el orden actual de las propuestas y cita pruebas existentes.

**Notas P2, no bloquean; aplican al PR de código** y prevalecen sobre lo que digan las secciones 2 y 3:

1. Cierre sin mapa (`campanas_cierre.py:168`): `terminar_prueba`, `mover_campana` e `iniciar_prueba` sí cierran como `obsoleta` / `anuncio_ausente` si el anuncio falta de la foto. Probar ese caso en el arnés de paridad.
2. Orden de motivos (`politica.py:525`, ajuste de ACoS de anuncio, y `politica.py:457`, fuga): conservar exactamente el orden actual; no reordenar los rechazos antes que los indeterminados.
3. Candados de `tests/test_architecture.py`: ajustar el de tamaño en el commit exacto donde `politica.py` baje a 900 líneas o menos, y el de pureza en el commit donde se borren `refresco.py` y `campanas_cierre.py`.

Nota operativa: a la sesión de Opus en Windows se le rechazó el permiso en `gh api` / `ao review submit`; el veredicto se tomó textual de su salida.
