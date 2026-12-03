# Runbook ai-review-publish: dependencia de la politica de eventos de Actions

Este runbook explica por que el gate `ai-review-publish` dejo de arrancar el
2026-12-03, que se mide para confirmarlo y que se toca para recuperarlo. No es
codigo del repo: la pieza que se rompio es una politica de GitHub Actions fuera
del arbol de trabajo.

## Sintoma

- Todo evento `pull_request_target` de `.github/workflows/ai-review-publish.yml`
  termina en `startup_failure` con **cero jobs** y sin anotaciones en
  `check-runs` (por ejemplo, runs `47166866859`, `47163536300`, `47163437524`,
  `47150414171`, `47149298705`).
- El check obligatorio `reconcile` de `master` no se publica, asi que ningun PR
  puede integrarse. La proteccion de `master` exige `reconcile` y tiene
  `enforce_admins: true`, de modo que `--admin` no es una salida valida.
- `workflow_dispatch` con `pr_number` si corre (por ejemplo, run `47166606988`,
  `conclusion: success`), lo que descarta un error de sintaxis del YAML.

## Causa raiz medida

El run trae una sola anotacion, literal:

> GitHub restricts `pull_request_target` on public repositories by default. To
> allow the event trigger, configure an Actions policy.

Orbit es un repositorio publico. Desde el 2026-12-02 GitHub aplica una politica
de eventos por defecto que bloquea `pull_request_target` en repos publicos
(ver `https://gh.io/securely-using-pull_request_target`). Cuando la politica
bloquea el evento, el run nace como `startup_failure` y el workflow nunca se
instancia; por eso no hay jobs, ni logs, ni checks que evaluar.

Datos que confirman el diagnostico:

- `.github/workflows/ai-review-publish.yml` no cambia desde `793640d7`
  (2026-11-15). El fallo empieza el 2026-12-03 ~06:51 UTC, con los primeros PRs
  nuevos, y no coincide con ningun commit de `master`.
- `master` en `4b2dec1a` arranca bien el mismo archivo por `workflow_dispatch`
  (run `47166606988`): el YAML es valido.
- `GET /repos/gon0801/goncloud-Orbit/actions/policies` devolvia
  `total_count: 0`: no habia politica explicita, asi que aplicaba la default.
- `gh run rerun` no sirve: un run en `startup_failure` responde
  `This workflow run cannot be retried`.

## Arreglo aplicado

Se creo una politica de eventos **acotada al unico workflow** que necesita el
evento, con `enforcement: active`. No se toco la proteccion de `master`, no se
uso `--admin` y no se cambio ningun YAML.

```http
POST /repos/gon0801/goncloud-Orbit/actions/policies
{
  "name": "Permitir pull_request_target solo en el publicador de ai-review",
  "enforcement": "active",
  "conditions": {
    "workflow_path": {
      "include": [".github/workflows/ai-review-publish.yml"],
      "exclude": []
    }
  },
  "rules": [
    {
      "type": "restrict_action_events",
      "parameters": {
        "allowed_events": ["pull_request_target", "issue_comment", "workflow_dispatch"]
      }
    }
  ]
}
```

Respuesta: `id: 21644`, `enforcement: active`, condiciones y regla identicas a
las enviadas. El workflow solo declara esos tres eventos, asi que la lista
permitida no recorta nada que el gate use.

Por que `pull_request_target` y no `pull_request`: el coordinador debe correr
codigo confiable de la rama base con token de escritura. Con `pull_request` el
YAML y el checkout salen del merge del PR, es decir, de codigo que la rama
controla, y esa rama podria publicar checks con token de escritura. El workflow
actual no hace checkout del head (solo de la base y del CLI fijado por SHA), que
es justo el uso que la politica permite y que la guia de GitHub exige para
habilitar el evento.

## Verificacion

- Un PR de humo en borrador genero el run `47169727071`: el workflow **arranca**
  y el job se salta por el `if:` de borrador (antes: `startup_failure`).
- Al marcarlo listo, el run `47169836626` (`pull_request_target`,
  `ready_for_review`) termino en `success`.
- En el head del PR de humo, `reconcile` aparece como `completed / success`, o
  sea que el check obligatorio vuelve a publicarse. El PR de humo y su rama se
  cerraron y borraron despues de la prueba.

## Efecto sobre PRs ya abiertos

La politica solo habilita eventos **nuevos**. Un PR que ya tiene sus runs en
`startup_failure` (por ejemplo el #841) necesita un evento fresco para que el
check aparezca: un push a su rama o pasar de borrador a listo. No hace falta
cerrar ni recrear el PR.

## Como revertir o revisar

```bash
gh api repos/gon0801/goncloud-Orbit/actions/policies \
  --jq '.policies[] | {id,name,enforcement,conditions,rules}'
gh api -X DELETE repos/gon0801/goncloud-Orbit/actions/policies/21644
```

Si se borra la politica, el gate vuelve a `startup_failure` en silencio y
`master` queda sin forma de integrar. Cualquier cambio que agregue eventos
nuevos a `ai-review-publish.yml` debe reflejarse en `allowed_events`.
