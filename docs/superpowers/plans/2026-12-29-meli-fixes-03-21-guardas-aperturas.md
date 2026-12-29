# MELI FIXES 03, bloque 2.1: una sola guarda de apertura y una sola tarjeta por regla

Base: `2a47fad2458b4b195bf2ab6c9bfd0c1612158919` (ya trae la Etapa 1 de anuncios: 1.1 ROAS y ciclo sin margen). Encargo de David del 2026-12-29, punto 2.1. Este PR es solo el plan.

Es un refactor que conserva la conducta, con **una** diferencia aceptada por David: el texto de la tarjeta del primer día pasa a ser el del segundo. El código **se integra solo después de desplegar y comprobar la Etapa 1**.

Sin migraciones, sin cambios en `config_version` y sin escrituras a Mercado Libre, Amazon, Shopify ni Odoo.

## 1. Estado actual verificado en `2a47fad2`

### 1.1 Las nueve repeticiones de abierta / cooldown / intenta / motivo

`app/meli_ads/politica.py` (`evaluar_meli_ads`, líneas 194-293) y `app/meli_ads/aperturas.py`:

| # | Tipo | Líneas | Requisito antes de `abierta` | Orden de vetos | ¿`abierta`/`cooldown` dejan motivo? |
|---|---|---|---|---|---|
| 1 | `subir_presupuesto` (campaña) | politica 233-241 | | abierta, cooldown | no (silencio) |
| 2 | `pausar_fuga_30d` | politica 246-252 | | abierta, cooldown | no |
| 3 | `ajustar_acos_margen` (anuncio) | politica 256-262 | | abierta, cooldown | no |
| 4 | `ajustar_acos_margen` (campaña) | politica 271-281 | | abierta, cooldown | no; su clave de motivo es `ajustar_acos_margen_campana:<id>` |
| 5 | `incluir_publicacion`, sin mapa | aperturas 71-77 | | abierta, cooldown | no |
| 6 | `incluir_publicacion`, con mapa | aperturas 113-128 | destino `activar_aqui` / `mover_y_activar`; si no, `anuncio_no_detenido` o `destino.motivo` | abierta, cooldown | sí |
| 7 | `mover_campana` | aperturas 129-145 | destino `mover`; si no, `destino.motivo` | abierta, `movido_recientemente`, cooldown | sí |
| 8 | `iniciar_prueba` | aperturas 146-171 | `historial_no_disponible`; destino `prueba`, si no `prueba_ya_hecha` o `destino.motivo` | abierta, `prueba_ya_hecha`, `anti_ping_pong`, cooldown | sí |
| 9 | `terminar_prueba` | aperturas 221-232 | | abierta, cooldown | sí |

Los rangos aproximados del encargo (`politica.py:216-281`, `aperturas.py:50-232`) caen sobre estas líneas.

`_reglas_anuncio` (aperturas 98-171) recibe **10 parámetros** (`entrada`, `previo`, `anuncio`, `destino`, `abiertas`, `fechas_prueba`, `propuestas`, `candidatas_incluir`, `candidatas_prueba`, `motivos`) y **muta 4** (`propuestas`, `candidatas_incluir`, `candidatas_prueba`, `motivos`). El bloque que aplica el cupo de inclusión y reescribe motivos está dos veces (80-86 y 208-215).

Motivos sin evaluación de regla: mapa ilegible (`_mapa_ilegible`, 90-95), sin mapa (`mapa_no_configurado`, 78-79) y la señal `senal_estructura:<alto>` (192-193).

El respaldo `motivo or "sin_propuesta"` no se alcanza nunca: `intenta` (`reglas/base.py:107-115`) solo devuelve propuesta vacía cuando `evalua` devolvió un motivo.

### 1.2 Orden que hay que conservar

1. `subir_presupuesto`, en el orden de `entrada.campanas`.
2. Por anuncio, en el orden de `entrada.anuncios`: fuga y luego ACoS de anuncio.
3. `mover_campana`, en orden de anuncios.
4. Inclusiones elegidas por el cupo (impacto descendente, `item_id`).
5. Pruebas elegidas (contribución descendente, `item_id`; cupo de presupuesto y tope de 30 por campaña).
6. `terminar_prueba`, en `sorted(en_prueba)`.
7. ACoS de campaña, en orden de campañas.

Ese orden fija los `id` de las propuestas. También se conservan: `refrescos` en el orden de las abiertas vigentes, los cierres de `detectar_cierres` (no se tocan) y que un cierre de este ciclo cuenta para las aperturas del mismo ciclo.

### 1.3 Abrir y refrescar: dos textos por regla

Cada regla tiene `abre` y `refresca` por separado. `refresco_de` (`reglas/base.py:118-138`) solo corre para propuestas que **ya estaban abiertas**, así que `/cortes` muestra el texto de `abre` el primer día y el de `refresca` desde el segundo.

| Regla | `abre` / `refresca` | `resumen` al abrir → al refrescar | Claves de `contexto` que hoy solo tiene el refresco o cambian | `titulo` / `accion_humana` |
|---|---|---|---|---|
| `subir_presupuesto` | `presupuesto.py:163-191` / `194-218` | «La campaña topa su presupuesto y su ACoS (20.0000 %) queda bajo el margen ponderado por ventas (30.0000 %).» → «Gasto en 30 días: $7200.00 MXN. Ventas: $36000.00 MXN. ACoS: 20.00 %. Margen ponderado: 30.00 %. Presupuesto actual: $240.00 MXN; días topados: 30 de 30.» | `+budget` | El refresco recorta espacios del nombre en el título |
| `pausar_fuga_30d` | `fuga.py:112-139` / `142-161` | «Gasto de $300 MXN y 150 clics en 30 días con $0 ventas confirmado contra el API.» → «Gasto en 30 días: $300.00 MXN. Clics: 150. Ventas: $0.00 MXN. Confirmación de Mercado Libre: sin ventas.» | ninguna | iguales |
| `ajustar_acos_margen` anuncio | `acos_anuncio.py:97-124` / `127-150` | «ACoS de 20.0000 % contra un margen de 10 %: el exceso de gasto es de $300.0000 MXN en 30 días.» → «Gasto en 30 días: $600.00 MXN. ACoS: 20.00 %. Margen: 10.00 %. Exceso de gasto: $300.00 MXN.» | `+acos_30d`, `+margen_pct` | iguales |
| `ajustar_acos_margen` campaña | `acos_campana.py:128-168` / `171-206` | Con ventas: «La campaña gasta $X MXN con ACoS de Y % sobre un margen ponderado de Z %.» → «Gasto en 30 días: $X MXN. ACoS: Y %. Margen ponderado: Z %.» (la frase «Revisa si conviene pausarla: …» queda igual). Sin ventas: solo cambia `$3000` → `$3000.00` | `+acos_30d`, `+margen_ponderado`; sin ventas, `cobertura_ventas` pasa de `"0"` a `null` | El refresco recorta espacios del nombre en el título |
| `incluir_publicacion` | `inclusion.py:128-168` / `171-195` | «Publicación activa con stock 12 y margen 30 %: 3 órdenes en 90 días y sin publicidad.» → «Stock: 12. Margen: 30.00 %. Órdenes en 90 días: 3.» («Va a la campaña X.» queda igual) | `+campana_actual` (`null` si no hay que mover); sin mapa, además `+campana_id`, `+campana`, `+grupo` en `null` | Solo si la campaña destino no tiene nombre (nota P2-1) |
| `mover_campana` | `movimiento.py:76-101` / `104-124` | «Corre en A y su margen de 41 % la pone en B.» → «Campaña actual: A. Margen: 41.00 %. Campaña destino: B.» | `+permalink` | Solo sin nombre de destino (P2-1) |
| `iniciar_prueba` | `prueba_inicio.py:97-132` / `135-161` | «No vendió en 90 días, tiene stock 20 y margen 45 %: hay presupuesto sin usar.» → «Stock: 20. Margen: 45.00 %. Órdenes en 90 días: 0. Gasto de referencia por día: $40.00 MXN. Va a la campaña C_ALTO.» | `+ordenes_90d`; `contribucion_mxn` y `gasto_referencia_dia` pasan de `format(x, "f")` a `str(x)` | Solo sin nombre de destino (P2-1) |
| `terminar_prueba` | `prueba_fin.py:87-106` / `109-129` | «Recibió 260 clics desde el inicio de la prueba y no vendió.» → «Clics desde el inicio de la prueba: 260. Gasto: $295.00 MXN. Órdenes en 90 días: 0.» | `+ordenes_90d`, `+permalink`; `cost_prueba` pasa del valor cuantizado a 4 decimales a la suma cruda | iguales |

Los textos entre comillas con números son salida real: se capturaron al correr las pruebas de la base con un plugin desechable que arma cada apertura con `refresca` (97 aperturas entre las 8 reglas). El de ACoS de campaña con ventas y las columnas de «sin nombre» salen de leer el código.

`dinero_en_juego` no cambia en ninguna regla (contrato en 2.2). `snapshot_antes` y `valores_sugeridos` tampoco.

`contexto` llega a la pantalla solo por `lectura._frase` (usa `campana`, `campana_actual`, `campana_destino`, `clics_prueba`) y `permalink`. Con la tarjeta única, las aperturas de `mover_campana` y `terminar_prueba` enseñan «Ver publicación» desde el primer día; hoy lo ganan el segundo.

### 1.4 El mismo patrón en otros lados (regla 2)

Búsquedas: `grep -rnE '"abierta"|"cooldown"|en_cooldown' app --include=*.py` y `grep -rnE 'def refresc|refresca\(|def abre\b|snapshot_antes' app --include=*.py`.

| Hallazgo | Qué es | Decisión |
|---|---|---|
| `meli_ads/politica.py`, `meli_ads/aperturas.py` | las nueve repeticiones | **entran** |
| `meli_ads/reglas/*.py` | las ocho parejas `abre`/`refresca` | **entran** |
| `optimizer/cycle_hoja.py:564, 648`, `optimizer/cycle_grupos.py:235` | cooldown del motor de Amazon (`goals.en_cooldown`, consulta a la base, cuenta saltos) | fuera: no hay «propuesta o motivo» por tipo ni tarjeta |
| `precio/reglas.py` (~línea 300) | un solo cooldown dentro de una escalera de una regla | fuera: no se repite |
| `promos/evaluacion.py` | sin guardas de este tipo | fuera |
| `meli_ads/lectura.py:147-164` (`_objetivo_sugerido`) | rama por `(tipo, nivel)` al leer | fuera: es presentación de ACoS, no apertura |
| `meli_ads/aperturas.py:37-45` y `pruebas.py:214-246` | dos selecciones «ordena y toma N» | se quedan: los topes son distintos |

No hay otra pantalla ni plataforma con la pareja abrir/refrescar.

## 2. Diseño (`architect`)

Quién toca qué: `evaluar_meli_ads` queda como dueño del ciclo (cierres, vigentes, refrescos, bloqueos); `aperturas` queda como único dueño de abrir; cada regla queda como dueña de decidir, presentar y sellar su tipo. `ciclo.py`, `lectura.py`, `campanas.py`, `pruebas.py`, `tipos.py` y `acos.py` no cambian.

### 2.1 La guarda: tres formas comparadas

**A. Extraer un ayudante y dejar los lazos.** `_intenta_guardada(clave, abiertas, vetos, ...)` llamado desde los mismos sitios. Diff mínimo y quita la repetición de cuatro líneas, pero un tipo nuevo sigue exigiendo escribir dentro de un lazo, los cupos siguen a mano y `_reglas_anuncio` conserva sus acumuladores. No cumple «agregar un tipo sin tocar los lazos».

**B. Cada `Regla` declara sus sujetos y vetos y un lazo recorre `REGLAS`.** Cambia el orden: hoy fuga y ACoS se intercalan por anuncio, y mover, incluir y prueba también; recorrer por regla obliga a reordenar al final. Además mete estado del ciclo (abiertas, destinos, cupos) en las reglas, contra lo que dice hoy `reglas/base.py`. El mismo tipo se porta distinto con y sin mapa (callado o no), así que la regla tampoco es dueña de eso. Descartada.

**C (elegida). Tabla de fases con ofertas, una sola evaluación.** Cada tipo aporta una función que describe la oportunidad; una función decide; un lazo recorre la tabla.

```python
# app/meli_ads/aperturas.py
@dataclass(frozen=True)
class Ciclo:
    entrada: Entrada                      # la efectiva, con los cierres del ciclo
    previo: Previo
    abiertas: frozenset[tuple[str, str, str]]
    destinos: Mapping[str, Destino]       # vacío sin mapa legible
    fechas_prueba: Mapping[str, dt.date]
    incluir_abiertas: int
    pruebas_abiertas: int

@dataclass(frozen=True)
class Oportunidad:
    clave: tuple[str, str]                # (tipo, nivel) en REGLAS
    entidad_id: str
    pedido: Pedido | None = None
    no_aplica: str | None = None          # requisito: gana sobre `abierta`
    veda: str | None = None               # gana sobre `cooldown`, no sobre `abierta`
    callada: bool = False                 # abierta/cooldown no dejan motivo

def evalua_oportunidad(ciclo: Ciclo, o: Oportunidad) -> PropuestaNueva | str | None:
    """La propuesta, el motivo de abstención, o `None` si calla."""
    # no_aplica → abierta → veda → cooldown → evalua → abre

FASES = (                                  # (sujetos, ofertas por sujeto)
    (_campanas,  (ofrece_presupuesto,)),
    (_anuncios,  (ofrece_fuga, ofrece_acos_anuncio)),
    (_anuncios,  (ofrece_inclusion, ofrece_movimiento, ofrece_prueba,
                  ofrece_fin_sin_mapa)),
    (_en_prueba, (ofrece_fin_prueba,)),    # vacío sin mapa
    (_campanas,  (ofrece_acos_campana,)),
)
CUPOS = {INCLUIR: _cupo_inclusion, INICIAR: _cupo_pruebas}   # al cerrar su fase, en este orden

def abre_oportunidades(entrada, vigentes, previo) -> tuple[list[PropuestaNueva], dict[str, str]]: ...
```

- El lazo es uno: por fase, por sujeto, por oferta. Lo que devuelve texto va a `motivos`; lo que devuelve propuesta va a la lista, o a candidatas si su clave está en `CUPOS`. Los cupos se aplican al terminar la fase.
- `mapa_no_disponible` y `mapa_no_configurado` salen como `no_aplica`, así que ningún motivo se escribe fuera de ese camino salvo `senal_estructura`, que no es una oportunidad.
- Un tipo nuevo es: su módulo de regla, su fila en `REGLAS`, su `ofrece_x` añadida a una tupla de `FASES` y, si tiene tope, su entrada en `CUPOS`. El lazo no cambia.
- `_cupo_pruebas` arma las tuplas que `pruebas.selecciona_pruebas` ya recibe; esa función no cambia.
- La clave de motivo es `f"{tipo}:{id}"`, con la excepción `ajustar_acos_margen_campana`, en una sola función.
- `politica.evaluar_meli_ads` sustituye sus tres lazos y la llamada a `de_campana` por `abre_oportunidades`. `_reglas_anuncio`, `_con_mapa`, `_sin_mapa`, `_mapa_ilegible` y `de_campana` desaparecen; no tienen llamadores fuera del paquete.

### 2.2 La tarjeta: una función por regla

Alternativa descartada: que `refresca` llame a `abre`. `abre` usa datos que solo existen cuando la condición se cumple, y el refresco corre justo cuando pueden faltar. La dirección que sirve es la contraria: abrir usa la tarjeta, que ya tolera datos ausentes.

```python
# app/meli_ads/reglas/base.py
@dataclass(frozen=True)
class Sello:                              # solo lo que se fija al abrir
    snapshot_antes: Mapping[str, Any]
    valores_sugeridos: Mapping[str, Any]

@dataclass(frozen=True)
class Regla[M]:
    mide: Callable[[Entrada, str, Pedido | None, Previo], M]
    evalua: Callable[[Entrada, M], str | None]
    tarjeta: Callable[[Entrada, M], Tarjeta]           # abrir Y refrescar
    sella: Callable[[Entrada, M, Tarjeta], Sello]      # solo abrir
    cierra: Callable[[Entrada, PropuestaAbierta, Previo], Observacion | None]
    frase: Callable[[Mapping[str, Any], str], str] = frase_por_omision
```

`intenta` es el **único** sitio que construye `PropuestaNueva`, con `tarjeta` + `sella`; `refresco_de` usa la misma `tarjeta`.

Contrato:

- `Tarjeta.dinero` es el valor que hoy guarda la apertura: crudo en presupuesto y fuga, cuantizado en los demás (`prueba_fin` debe cuantizar). `refresco_de` sigue cuantizando. Así apertura y refresco quedan idénticos a la base.
- La tarjeta acepta `pedido = None` (inclusión sin mapa). **No** se le pasa `Pedido(None, None)` a `mide` al abrir: `inclusion.evalua` lo leería como destino no activo (`campana_destino_no_activa`).
- En ACoS de campaña, `valores_sugeridos` sale de `tarjeta.pedido` (`configurar` → `acos_target`; `pausar` → `pausar: true`), sin calcular `accion_acos` dos veces. Al abrir coinciden: `evalua` garantiza margen y cobertura, y sin ventas ambos piden pausar.
- `snapshot_antes` solo lo produce `sella`. El refresco no lo escribe.

Los módulos siguen apuntando en un sentido (`politica` → `aperturas` → `reglas` → `base`), sin imports diferidos. Ningún techo de `tests/test_architecture.py` sube; los módulos del paquete están muy por debajo de 900 líneas.

## 3. Matriz de fallos

Entrada real del ciclo: `ejecutar_ciclo_meli_ads` (`app/meli_ads/ciclo.py:507`). Entrada real de la pantalla: `leer_propuestas_meli` (`app/meli_ads/lectura.py:364`). El bloque no hace HTTP: ni el ciclo ni las reglas hablan con Mercado Libre, así que 429/500/401/403 solo les llegan como «la ingesta no corrió» o «dato ausente». Ninguna lectura ni escritura cambia; la columna de prueba cita lo que la sostiene.

| Frontera y entrada | (1) A qué nivel se mide y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio a medias | (5) Prueba |
|---|---|---|---|---|---|
| Candado y modo: `ejecutar_ciclo_meli_ads` → `modo_vigente` | Por plataforma (MeLi): el modo es global | SQL: el error sube y la transacción se deshace | `off` o sin clave: no lee ni escribe | Candado `pg_advisory_xact_lock` compartido con el cambio de modo | `test_ciclo_off_y_sin_ingesta_no_escriben_nada`, `test_candado_meli_ads_modo_es_exclusivo_entre_conexiones` |
| Ingesta: `_ingesta_cubre` | Por día (`fecha_corte` = D-1 en México) | 429/500/401 de la API dejan la corrida no `ok`: el ciclo se abstiene y no toca abiertas | Igual | Cambio de día: exige una corrida posterior al cierre de D-1 | `test_ingesta_429_401_y_respuesta_vacia_son_el_mismo_camino_real` |
| Margen: `leer_margenes_meli_para_ads` | Por publicación (48 h); campaña ponderada por ventas con cobertura ≥ 80 % | Sin fila: `margen_publicacion_no_disponible`; sin ninguna: `margen_no_disponible`. No abre ni caduca por eso | La tarjeta dice «sin dato actual»; el ajuste de campaña conserva lo último pedido | Refresco de cada ciclo; la apertura nunca se crea sin el dato | `test_ciclo_margen_de_48h_se_mide_por_publicacion`, `test_ciclo_sin_fila_efectiva_fresca_apaga_el_margen` |
| Catálogo: `_lee_catalogo` | Por publicación (48 h): una fresca no revive a las demás | Incompleto: stock y estado `None` para esa publicación | Inclusión y prueba se abstienen; las abiertas se conservan | Sin efecto de reinicio: solo lectura | `test_ciclo_incluir_no_caduca_sin_catalogo_y_respeta_anti_ping_pong` |
| Ventas 90 días: `_lee_ledger` | Frescura global (72 h); órdenes por publicación | Rancio: `ledger_no_disponible`; con fuente fresca, ausencia = 0 | Inclusión y fin de prueba no abren ni cierran | Ventana móvil por `fecha_corte` | `test_ciclo_ledger_viejo_y_clics_ilegibles_no_abren_ni_cierran` |
| Mapa: `_lee_mapa` | Global (`config_version`) | Ausente: `mapa_no_configurado`; ilegible: `mapa_no_disponible`. Estas dos ramas son las que pasan a `no_aplica` | Mapa ilegible no abre ni cierra nada del destino | Cambio de mapa: se cierra `destino_cambio` y se reabre en el mismo ciclo (sin cambio) | `test_mapa_ilegible_no_abre_ni_cierra_nada_del_destino`, `test_inclusion_legacy_sin_mapa_sigue_igual_y_marca_mapa_no_configurado` |
| Historial de pruebas: `_lee_historial_pruebas`, `_lee_dias_prueba` (savepoint) | Por modo y publicación | Fallo SQL: `historial_no_disponible`, historial vacío | Fuga y prueba se abstienen y sus abiertas no se cierran | Solo cuenta el modo vigente | `test_ciclo_sigue_si_la_lectura_del_historial_falla`, `test_ciclo_solo_cuenta_pruebas_del_modo_vigente` |
| Abiertas y cierres recientes (`_SQL_ABIERTAS`, `_SQL_CIERRES_RECIENTES`): la guarda | Por `(tipo, nivel, entidad)`, que es lo que identifica una tarjeta | SQL: aborta el ciclo entero; nunca se abre creyendo que no hay abiertas | Sin base no hay ciclo | Descarte y aplicada fijan cooldown; los cierres del ciclo valen en el mismo ciclo | `test_ciclo_abre_propuestas_y_no_duplica_en_la_segunda_corrida`, `test_cooldown_30_dias_tras_descarte_y_14_tras_aplicada`, `test_reactivacion_no_escapa_del_bloqueo_de_la_pausa_del_mismo_ciclo` |
| Refrescos previos: `_lee_ultimo_mostrado` | Por propuesta: lo último que David vio | Sin fila: se usa lo de la apertura | SQL: aborta el ciclo | Refrescos guardados con texto viejo se siguen leyendo: el formato no cambia | `test_refresco_viejo_sin_ventas_se_toma_como_pausar`, `test_refresco_viejo_con_ventas_se_toma_como_configurar` |
| Escritura: `_persiste` | Por ciclo, una transacción | Error de base: no queda evaluación, cierre ni apertura a medias | No aplica | Reinicio a la mitad: rollback; el ciclo siguiente repite | sin cambio de código; `test_paso_exacto_del_despliegue_y_segundo_ciclo_sin_cambios` cubre la repetición |
| Pantalla: `leer_propuestas_meli` | Por propuesta: refresco si existe, si no la apertura | Lectura fallida: `disponible=False`, `/cortes` en 200 | Modo distinto de `live`: no consulta tablas MeLi Ads | Tras desplegar, las abiertas viejas muestran su refresco como hoy | `test_error_sql_real_deja_cortes_y_chrome_en_200_con_amazon_intacto`, `test_ciclo_refresca_y_cortes_muestra_datos_de_hoy_sin_tocar_la_apertura` |
| Descarte: `descartar_propuesta` | Por propuesta | 404 / 409 / 422 sin cambio | No depende de las reglas | Solo `live` | `test_descarte_valida_actor_dias_y_estado` |

## 4. PR de código

Un PR, contra `master` con la Etapa 1 ya desplegada. Antes de empezar se confirman las líneas y la base; si `app/meli_ads/` cambió desde `2a47fad2`, se repite 1.1 a 1.3.

### 4.1 Unidades, cada una verificable

| Unidad | Qué hace | Cómo se comprueba |
|---|---|---|
| U0 | Pruebas nuevas: (1) candado: `en_cooldown(` se llama en un solo sitio de `app/meli_ads/`; (2) candado: `PropuestaNueva(` solo en `reglas/base.py`; (3) conducta: la fila que abre `ejecutar_ciclo_meli_ads` es igual (`titulo`, `accion_humana`, `resumen`, `contexto`) al refresco del ciclo siguiente con los mismos datos; (4) la misma igualdad por `evaluar_meli_ads` para las 8 reglas | **Rojas** en la base (hoy 9 llamadas, 8 módulos y textos distintos) |
| U1 | Guarda única: `Ciclo`, `Oportunidad`, `FASES`, `CUPOS`, `abre_oportunidades` | Candado 1 en verde; comparación de 4.2 contra la base con **cero** diferencias |
| U2 | Tarjeta única: `tarjeta` + `sella` en las 8 reglas | Pruebas 2, 3 y 4 en verde; comparación contra U1 con la única diferencia de 4.2 |
| U3 | Docstrings, ficha `.cursor/skills/verify-orbit/features/cortes.md` (abrir y refrescar pintan la misma tarjeta), `graphify update .` local | Suite completa y `pre-commit` |

**Pruebas existentes.** Con la tarjeta única simulada, los nueve archivos de MeLi Ads y arquitectura dan 268 pasan, 1 falla, 2 omitidas (base: 269 pasan, 2 omitidas). Cambia una sola expectativa:

- `tests/test_meli_ads_campanas.py:1809`: `"campana_actual" not in sin_campana.contexto` pasa a `sin_campana.contexto["campana_actual"] is None`. Razón escrita: la tarjeta del segundo día ya trae la clave en `null`; `frase` trata igual `null` y ausente.

La simulación cubre la tarjeta, no la guarda nueva. Cualquier otra expectativa que haya que cambiar detiene la unidad hasta explicarla.

### 4.2 Red de seguridad: JSON idéntico

Guion desechable en `.tmp-ao/`, no se versiona; su salida se pega en el PR.

1. Extrae `app/` del commit anterior con `git archive` a `.tmp-ao/base/`. Un proceso por árbol, mismo generador y misma semilla, al menos **5,000** entradas aleatorias.
2. Entrada real: `politica.evaluar_meli_ads`; se compara `evaluacion_como_json`. `cierres`, `bloqueos`, `motivos` (como diccionario: `jsonb` no guarda orden), `refrescos` y el **orden y número** de `propuestas`, idénticos; de cada propuesta, `tipo`, `nivel`, `entidad_id`, `dinero_en_juego`, `snapshot_antes` y `valores_sugeridos`, idénticos. Si la base lanza, la nueva lanza el mismo error.
3. La diferencia aceptada no es una lista de exclusiones, es un valor esperado: para cada propuesta de la base, el proceso base la convierte en `PropuestaAbierta` y calcula `refresco_de` sobre la misma entrada. `titulo`, `accion_humana`, `resumen` y `contexto` nuevos deben ser **exactamente** ese refresco.
4. El generador respeta lo que `ciclo.py` garantiza: ids únicos, e `historial_disponible = False` implica historial y días de prueba vacíos. Sin eso, `terminar_prueba` podría abrirse con «sin dato actual» en un estado que el ciclo real no produce.
5. Cobertura obligatoria, con conteos en la salida y ninguno en cero: las 8 reglas en propuestas, refrescos y cierres; `abierta`, `cooldown`, `movido_recientemente`, `prueba_ya_hecha`, `anti_ping_pong`, `historial_no_disponible`, `mapa_no_disponible`, `mapa_no_configurado`, `tope_abiertas`, `tope_campana`, `sin_presupuesto_libre` y `senal_estructura`.
6. Datos reales, solo lectura (`docs/evidencia/arreglos-01/lee_prod.sh`): las entradas congeladas de `meli_ads_evaluacion` se reconstruyen a `Entrada` y pasan por la misma comparación. Los JSON quedan en `.tmp-ao/`, no en el repo.

### 4.3 Pantalla

Skill `verify-orbit`, ficha `features/cortes.md`: `launch`, `doctor`, `drive-cortes`, `cleanup` (en WSL; en Windows, base desechable de `tests/helpers/pg.py` en 55449 con `uvicorn` y `curl`). Con la siembra MeLi de `tests/test_meli_ads_ui.py` en modo `live`: un ciclo, `curl /cortes` y `/api/dashboard/cortes`; segundo ciclo, otra vez. En la base el texto cambia entre ambos; con el cambio es el mismo, salvo el aviso «Estos datos son del día en que se abrió», que desaparece al haber refresco. Se revisan también `texto` y «Ver publicación».

### 4.4 Despliegue

Con la Etapa 1 desplegada y comprobada: `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh`. Comprobación de solo lectura: `/cortes` antes y después con los mismos datos, y el primer ciclo posterior (cierres, aperturas y motivos explicados). Si ese ciclo no abre nada, el texto del primer día queda «sin caso vivo». Reversa: revertir el commit y redesplegar; no hay datos que deshacer.

## 5. Notas P2 y residuales (regla 4)

- **P2-1.** Campaña destino sin nombre: el primer día pasará a decir lo que hoy dice el segundo. Inclusión con movimiento pierde «Muévela a la campaña <id>» y queda «Activa esta publicación…»; mover dice «a la campaña que le toca por su margen»; prueba dice «en la campaña sin dato actual». La conducta del segundo día ya es esa; corregirla cambiaría textos que David no pidió. Se anota en el issue de seguimiento.
- **P2-2.** El resumen de apertura deja de decir «sin publicidad», «confirmado contra el API» y «hay presupuesto sin usar». El historial de cerradas muestra el resumen guardado al abrir, así que las futuras tendrán el formato nuevo; las ya guardadas no cambian. La frase principal de la tarjeta sigue diciendo «hay presupuesto sin usar».
- **P2-3.** El cooldown repetido del motor de Amazon (1.4) queda como está.
- **P2-4.** `lectura._objetivo_sugerido` sigue ramificando por tipo.
- Agregar un tipo nuevo sigue exigiendo su etiqueta en `etiquetas.py`; no es parte de los lazos.

## 6. Veredicto de revisión independiente (Opus)

**Aprobado, sin cambios requeridos (0 P0/P1).** Ronda 1, sobre el commit `b2c6df08536cfa01e71513fdde164413d8e6e153`, corrida `d3fd747e-ff7a-4021-ae74-6a05f1c4c925`.

Nota operativa: en Windows se le denegó al revisor el permiso para publicar (`gh api` / `ao review submit`), así que el veredicto no quedó en GitHub y la corrida figura como `failed` (`turn_ended_without_submit`). Se toma textual de su salida: «mi veredicto es **aprobado, sin cambios requeridos**».

Notas opcionales de Opus para el PR de código. Donde difieran de las secciones anteriores, valen estas:

1. **Rutas (1.4).** Las correctas son `app/cycle_hoja.py` y `app/cycle_grupos.py`, no `optimizer/...`.
2. **`intenta` (2.2).** Recibirá tipo y nivel para construir la propuesta; `Oportunidad.clave` ya los trae.
3. **Dinero (2.2).** Además de `prueba_fin`, también `prueba_inicio` y `acos_campana` deben redondear el dinero al refrescar.
4. **Campaña sin nombre (1.3).** En `terminar_prueba`, `contexto.campana` pasa del id a `null`. No se ve en pantalla.
