"""Prueba de conducta identica de la Etapa 2 del motor (solo la usa ese encargo).

    python tests/identidad/identidad.py --base <ref> [--head HEAD] [--pasos 1,2,3,4] [--siembra]

Pasos: 1 replay, 2 produccion, 3 llamadas, 4 goldens, 5 bateria. Los pedidos
corren a la vez. Corre con el python del venv del proyecto; los Postgres de
prueba son contenedores `motor-cierre-e2-<n>` que se borran al salir. Todo queda
en `.interno/identidad/<base>-<head>/`: `resumen.md` se puede publicar, el resto
lleva pujas y terminos y no.

Salida: 0 verde, 1 rojo. Con --siembra cada paso corre contra un head con un
error sembrado y el 1 es lo esperado; 2 significa que un error paso en verde.

`esperadas.txt` (junto a este guion) declara lo que un PR cambia a proposito:
`s<TAB>regex<TAB>reemplazo` sobre cada evento, o `prueba<TAB>regex` para sacar
una prueba de la comparacion. Cada escritura lleva el hash de su SQL: un cambio a
proposito se declara con `s<TAB>hash_viejo<TAB>hash_nuevo` (el resumen los da).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
TRABAJO = RAIZ / ".interno" / "identidad"
DOCKER = ["wsl", "--", "docker"] if os.name == "nt" else ["docker"]
PASOS = ("replay", "produccion", "llamadas", "goldens", "bateria")
VENTANAS_UTC = [
    "05:00-07:05",
    "08:05-08:35",
    "09:00-10:55",
    "11:25-11:50",
    "12:10-13:20",
    "13:30-14:15",
    "16:00-17:00",
    "17:30-17:45",
]
MOTOR = re.compile(
    r"app\.(apply|cycle|optimizer|retiro_anuncios|bloqueo|proteccion|lecturas_caso)"
    r"|from app import (\([^)]*|[^\n(]*)\b(apply|cycle|retiro_anuncios|bloqueo|proteccion_venta|"
    r"lecturas_caso)"
)
# Un error de una linea por paso: (archivo, patron, reemplazo); vale el primero que exista.
SIEMBRAS = {
    "replay": [
        ("app/optimizer/politica.py", r'(PASO_BAJA_SUAVE = Decimal\(")-0\.12', r"\g<1>-0.13"),
        ("app/optimizer/bid.py", r'(FACTOR_BAJA_SUAVE = Decimal\(")-0\.12', r"\g<1>-0.13"),
    ],
    "produccion": [
        ("app/optimizer/hygiene.py", r'(MOTIVO_SIN_BANDA = "sin_banda)"', r'\g<1>_sembrado"'),
    ],
    "llamadas": [
        (
            "app/apply_cola.py",
            r"(?s)(_SQL_VENCIDAS = .{0,400}?ORDER BY )encolado_at, id",
            r"\g<1>encolado_at DESC, id DESC",
        ),
    ],
    # Solo cambia un literal de un UPDATE: parametros y orden quedan iguales.
    "llamadas:literal": [
        ("app/cycle_persistencia.py", r"(rastro: ciclo muerto)", r"\g<1> sembrado"),
    ],
}


def corre(cmd, **kw) -> str:
    hijo = subprocess.run(cmd, capture_output=True, **kw)
    if hijo.returncode:
        error = hijo.stderr.decode("utf-8", "replace")[-3000:]
        raise RuntimeError(f"{cmd[:4]} salio con {hijo.returncode}:\n{error}")
    return hijo.stdout.decode("utf-8", "replace").strip()


def git(*args, en=RAIZ) -> str:
    return corre(["git", "-C", str(en), *args])


_CERROJO = threading.Lock()
_CERROJO_BASE = threading.Lock()


def arbol(sha: str, sufijo: str = "") -> Path:
    """Copia desechable del repo en `sha`, sin tocar la configuracion compartida."""
    destino = TRABAJO / "arboles" / f"{sha[:12]}{sufijo}"
    with _CERROJO:
        if not destino.exists():
            git("clone", "-q", "--shared", "--no-checkout", str(RAIZ), str(destino))
        # Sin un .git valido, `git -C` sube al repo que contiene la carpeta.
        if not os.path.samefile(git("rev-parse", "--show-toplevel", en=destino), destino):
            raise RuntimeError(f"{destino} no es la raiz de un clon: borrala y repite")
        # longpaths: en Windows las rutas de docs/ no caben dentro del arbol.
        largo = ("-c", "core.longpaths=true")
        git(*largo, "checkout", "-q", "--force", "--detach", sha, en=destino)
        git(*largo, "clean", "-qfd", en=destino)
    return destino


def siembra(sha: str, paso: str) -> Path:
    destino = arbol(sha, f"-siembra-{paso.replace(':', '-')}")
    for archivo, patron, reemplazo in SIEMBRAS[paso]:
        ruta = destino / archivo
        nuevo, veces = re.subn(patron, reemplazo, ruta.read_text(encoding="utf-8"), count=1)
        if veces:
            ruta.write_text(nuevo, encoding="utf-8", newline="")
            return destino
    raise RuntimeError(f"la siembra de {paso} ya no aplica: actualiza SIEMBRAS")


class Postgres:
    """Un Postgres desechable por tanda: los roles son del cluster."""

    def __enter__(self) -> str:
        for n in range(2, 80):
            self.nombre = f"motor-cierre-e2-{n}"
            hecho = subprocess.run(
                [*DOCKER, "run", "-d", "--name", self.nombre]
                + ["--label", f"ao.session={os.environ.get('AO_SESSION_ID', 'manual')}"]
                + ["--tmpfs", "/var/lib/postgresql/data", "-p", "127.0.0.1::5432"]
                + ["-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_USER=orbit"]
                + ["postgres:16", "-c", "fsync=off", "-c", "full_page_writes=off"]
                + ["-c", "max_connections=300"],
                capture_output=True,
            )
            if not hecho.returncode:
                break
            if b"already in use" not in hecho.stderr:
                raise RuntimeError(hecho.stderr.decode("utf-8", "replace"))
        puerto = corre([*DOCKER, "port", self.nombre, "5432/tcp"]).rsplit(":", 1)[1]
        for _ in range(60):
            listo = subprocess.run(
                [*DOCKER, "exec", self.nombre, "pg_isready", "-h", "127.0.0.1", "-U", "orbit"],
                capture_output=True,
            )
            if not listo.returncode:
                return f"postgresql://orbit@127.0.0.1:{puerto}/postgres"
            time.sleep(1)
        raise RuntimeError(f"{self.nombre} no arranco")

    def __exit__(self, *_exc) -> None:
        subprocess.run([*DOCKER, "rm", "-f", self.nombre], capture_output=True)


def pytest(tree: Path, archivos: list[str], salida: Path, dsn: str, extra: dict) -> dict:
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.unlink(missing_ok=True)
    temporales = salida.with_suffix(".tmp")
    temporales.mkdir(exist_ok=True)
    entorno = {k: v for k, v in os.environ.items() if not k.startswith("ORBIT_DSN")}
    entorno.update(
        ORBIT_TEST_DSN=dsn,
        PYTHONPATH=os.pathsep.join([str(tree), str(AQUI)]),
        PYTHONHASHSEED="0",
        IDENTIDAD_SALIDA=str(salida),
        TEMP=str(temporales),
        TMP=str(temporales),
        **extra,
    )
    entorno.setdefault(
        "ORBIT_CHROMIUM", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
    )
    with salida.with_suffix(".log").open("wb") as bitacora:
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "registro"]
            + [f"--basetemp={temporales / 'pt'}", *archivos],
            cwd=tree,
            env=entorno,
            stdout=bitacora,
            stderr=subprocess.STDOUT,
            timeout=5400,
        )
    if not salida.exists():
        raise RuntimeError(f"pytest no termino: ver {salida.with_suffix('.log')}")
    return json.loads(salida.read_text(encoding="utf-8"))


def en_tandas(tree: Path, archivos: list[str], destino: Path, tandas: int, extra: dict) -> dict:
    if not archivos:
        return {}
    grupos: list[list[str]] = [[] for _ in range(min(tandas, len(archivos)))]
    pesos = [0] * len(grupos)
    for archivo in sorted(archivos, key=lambda a: -(tree / a.split("::")[0]).stat().st_size):
        i = pesos.index(min(pesos))
        grupos[i].append(archivo)
        pesos[i] += (tree / archivo.split("::")[0]).stat().st_size

    def una(i: int) -> dict:
        with Postgres() as dsn:
            return pytest(tree, grupos[i], destino / f"tanda{i}.json", dsn, extra)

    total: dict = {}
    with ThreadPoolExecutor(len(grupos)) as hilos:
        for parte in hilos.map(una, range(len(grupos))):
            total.update(parte)
    return total


def pruebas_de(tree: Path, solo_motor: bool) -> list[str]:
    return [
        f"tests/{p.name}"
        for p in sorted((tree / "tests").glob("test_*.py"))
        if not solo_motor or MOTOR.search(p.read_text(encoding="utf-8"))
    ]


def lado_base(sha: str, clave: str, produce):
    """La base se calcula una vez por SHA y version de la herramienta."""
    fuentes = b"".join((AQUI / f).read_bytes() for f in ("registro.py", "identidad.py"))
    version = hashlib.sha256(fuentes).hexdigest()[:8]
    cache = TRABAJO / "cache" / f"{sha[:12]}-{version}-{clave}.json.gz"
    with _CERROJO_BASE:  # dos siembras del mismo paso piden la misma base
        if cache.exists():
            return json.loads(gzip.decompress(cache.read_bytes())), True
        datos = produce()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(gzip.compress(json.dumps(datos).encode()))
        return datos, False


# --- pasos 1 y 2: contenedor temporal en goncloud ---------------------------


def fuera_de_ventana() -> None:
    ahora = dt.datetime.now(dt.UTC)
    for margen in (0, 6):
        hora = (ahora + dt.timedelta(minutes=margen)).strftime("%H:%M")
        for ventana in VENTANAS_UTC:
            desde, hasta = ventana.split("-")
            if desde <= hora < hasta:
                raise RuntimeError(
                    f"no se entra a goncloud: {hora} UTC cae en la ventana {ventana} del motor"
                )


def en_goncloud(paso: str, base: Path, head: Path, relojes: list) -> dict:
    fuera_de_ventana()
    empaque = {}
    for lado, tree in (("base", base), ("head", head)):
        # Los archivos del arbol tal cual (asi la siembra tambien viaja).
        tar = subprocess.run(
            ["tar", "-czf", "-", "--exclude=__pycache__", "app"],
            cwd=tree,
            capture_output=True,
            check=True,
        ).stdout
        empaque[lado] = base64.b64encode(tar).decode()
    fuente = (AQUI / "remoto.py").read_text(encoding="utf-8")
    paquete = {"paso": paso, "relojes": relojes, "arboles": empaque, "fuente": fuente}
    cabeza, cuerpo = fuente.split("from __future__ import annotations\n", 1)
    guion = (
        f"{cabeza}from __future__ import annotations\nimport json\n"
        f"PAQUETE = json.loads({json.dumps(json.dumps(paquete))})\n{cuerpo}"
    )
    nombre = f"motor-cierre-e2-{paso}-{os.getpid()}"
    sesion = os.environ.get("AO_SESSION_ID", "manual")
    inspecciona = "docker inspect orbit-app-1 --format"
    remoto = (
        f"trap 'docker rm -f {nombre} >/dev/null 2>&1' EXIT HUP INT TERM; "
        f"timeout 900 docker run --rm -i --name {nombre} --label ao.session={sesion} "
        "--network orbit_default --cpus 2 --cpu-shares 128 --memory 2g --memory-swap 2g "
        f"--env-file <({inspecciona} '{{{{range .Config.Env}}}}{{{{println .}}}}{{{{end}}}}' "
        "| grep -E '^ORBIT_(DSN_READ|PG_HOST)=') "
        f"$({inspecciona} '{{{{.Image}}}}') nice -n 19 python -"
    )
    salida = corre(["ssh", "goncloud", remoto], input=guion.encode(), timeout=960)
    linea = next(li for li in salida.splitlines() if li.startswith("PAQUETE_SALIDA "))
    return json.loads(gzip.decompress(base64.b64decode(linea.split(" ", 1)[1])))


def paso_replay(base: Path, head: Path, destino: Path, _args) -> tuple[list, list]:
    r = en_goncloud("replay", base, head, [])
    (destino / "replay.json").write_text(json.dumps(r), encoding="utf-8")
    b, h = r["base"]["datos"], r["head"]["datos"]
    distintas = [i for i in sorted(set(b) | set(h), key=int) if b.get(i) != h.get(i)]
    conteos = r["head"]["conteos"]["replay"]
    rojos = []
    if distintas:
        rojos.append(f"{len(distintas)} decisiones se rejuegan distinto, ids {distintas[:20]}")
    if not conteos["ejercitadas"] or conteos["ejercitadas"] < conteos["en_base"]:
        rojos.append("no se ejercitaron todas las decisiones guardadas")
    return rojos, [f"- decisiones: {json.dumps(conteos)}"]


def paso_produccion(base: Path, head: Path, destino: Path, _args) -> tuple[list, list]:
    hoy = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0).isoformat()
    relojes = [
        ("hoy", hoy, True),
        ("2027-01-01", "2027-01-01T09:40:00+00:00", False),
        ("2027-02-08", "2027-02-08T09:40:00+00:00", False),
    ]
    for intento in (1, 2):
        r = en_goncloud("produccion", base, head, relojes)
        if r["base"]["datos"] == r["base2"]["datos"]:
            break
        if intento == 2:
            return ["las dos corridas de la base difieren: los datos cambian"], []
    (destino / "produccion.json").write_text(json.dumps(r), encoding="utf-8")
    b, h = r["base"]["datos"], r["head"]["datos"]
    rojos = []
    for clave in b:
        partes = [p for p in b[clave] if b[clave][p] != h.get(clave, {}).get(p)]
        if partes:
            rojos.append(f"{clave} difiere en {', '.join(partes)}")
    conteos = r["head"]["conteos"]
    if not sum(sum(c["decisiones"].values()) for k, c in conteos.items() if k.startswith("hoy")):
        rojos.append("hoy no hay ninguna decision: la comparacion esta vacia")
    if not sum(c["temporada"] for k, c in conteos.items() if k.startswith("2027-01-01")):
        rojos.append("el 2027-01-01 no hay decisiones de temporada: comparacion vacia")
    lineas = [f"- {clave}: {json.dumps(c)}" for clave, c in conteos.items()]
    lineas.append("- la guarda de plataforma se anula en las dos fechas simuladas, en ambos lados")
    return rojos, lineas


# --- pasos 3, 4 y 5: pruebas locales ----------------------------------------


def esperadas() -> tuple[list, list]:
    cambios, fuera = [], []
    ruta = AQUI / "esperadas.txt"
    if ruta.exists():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            partes = linea.split("\t")
            if partes[0] == "s":
                cambios.append((re.compile(partes[1]), partes[2]))
            elif partes[0] == "prueba":
                fuera.append(re.compile(partes[1]))
    return cambios, fuera


def paso_llamadas(base: Path, head: Path, destino: Path, args) -> tuple[list, list]:
    grabar = {"IDENTIDAD_GRABA": "1"}

    def graba(tree, carpeta, archivos):
        return en_tandas(tree, archivos, destino / carpeta, 3, grabar)

    with ThreadPoolExecutor(2) as hilos:
        futuro_b = hilos.submit(
            lado_base,
            args.base_sha,
            "llamadas",
            lambda: graba(base, "llamadas-base", pruebas_de(base, True)),
        )
        h = hilos.submit(graba, head, "llamadas-head", pruebas_de(head, True)).result()
        b, de_cache = futuro_b.result()
    cambios, fuera = esperadas()

    def limpia(eventos):
        for patron, nuevo in cambios:
            eventos = [patron.sub(nuevo, e) for e in eventos]
        return eventos

    comparables = [t for t in b if not any(p.search(t) for p in fuera)]
    faltan = [t for t in comparables if t not in h]
    distintas = [
        t for t in comparables if t in h and limpia(b[t]["eventos"]) != limpia(h[t]["eventos"])
    ]
    # Las distintas se repiten: head pasa si reproduce alguna traza que la base
    # tambien produce (carreras entre hilos). Si la base varia y head no coincide
    # nunca, la prueba no demuestra nada y se declara como inestable.
    vistas = {t: [limpia(b[t]["eventos"])] for t in distintas[:200]}
    for vuelta in range(3):
        ids = [t for t in distintas if t in vistas]
        if not ids:
            break
        b2, h2 = (
            en_tandas(arbol_, ids, destino / f"llamadas-repite-{n}{vuelta}", 1, grabar)
            for n, arbol_ in (("base", base), ("head", head))
        )
        for t in ids:
            vistas[t].append(limpia(b2[t]["eventos"]))
            if any(limpia(x[t]["eventos"]) in vistas[t] for x in (h, h2)):
                distintas.remove(t)
    inestables = [t for t in distintas if any(v != vistas[t][0] for v in vistas.get(t, []))]
    distintas = [t for t in distintas if t not in inestables]
    eventos = [json.loads(e) for t in comparables for e in b[t]["eventos"]]
    rutas: dict[str, int] = {}
    tablas: dict[str, int] = {}
    for e in eventos:
        if e[0] == "http":
            clave, cuenta = f"{e[1]} {re.sub(r'[0-9]{3,}', 'N', e[2].split('?')[0])}", rutas
        else:
            clave, cuenta = f"{e[1]} {e[2]}", tablas
        cuenta[clave] = cuenta.get(clave, 0) + 1
    rojos = []
    if not rutas or not tablas:
        rojos.append("no se grabo ninguna peticion o ninguna escritura")
    if faltan:
        rojos.append(f"faltan {len(faltan)} pruebas en head: {faltan[:5]}")
    if distintas:
        rojos.append(f"{len(distintas)} pruebas llaman o escriben distinto: {distintas[:10]}")

    def sql(lado):
        eventos = (json.loads(e) for t in distintas for e in limpia(lado[t]["eventos"]))
        return {" ".join(e[1:4]) for e in eventos if e[0] == "sql"}

    origen = "de cache" if de_cache else "corrida"
    por_ruta, por_tabla = (json.dumps(c, sort_keys=True) for c in (rutas, tablas))
    lineas = [
        f"- pruebas del motor comparadas: {len(comparables)} (base {origen}); fallan en la base:"
        f" {sum(1 for t in comparables if b[t]['estado'] == 'falla')}",
        f"- peticiones: {sum(rutas.values())}; por ruta: {por_ruta}",
        f"- escrituras: {sum(tablas.values())}; por tabla: {por_tabla}",
        f"- fuera por esperadas.txt: {len(b) - len(comparables)}; inestables en la base:"
        f" {len(inestables)} {inestables[:5]}",
    ]
    if distintas:
        antes, despues = sql(b), sql(h)
        lineas.append(
            f"- SQL que solo esta en la base: {sorted(antes - despues)[:10]};"
            f" solo en head: {sorted(despues - antes)[:10]}"
        )
    return rojos, lineas


def paso_goldens(base: Path, head: Path, destino: Path, args) -> tuple[list, list]:
    fotos = {}
    # Copias propias: este paso reescribe la foto y corre a la vez que los demas.
    copias = (
        ("base", arbol(args.base_sha, "-goldens")),
        ("head", arbol(args.head_sha, "-goldens")),
    )
    for lado, tree in copias:
        with Postgres() as dsn:
            r = pytest(
                tree,
                ["tests/test_cycle_goldens.py"],
                destino / f"goldens-{lado}.json",
                dsn,
                {"ORBIT_GOLDEN_ACTUALIZA": "1"},
            )
        if any(p["estado"] == "falla" for p in r.values()) or not r:
            return [f"los goldens no corren en {lado}"], []
        fotos[lado] = {
            p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((tree / "tests" / "goldens").glob("*.json"))
        }
    rojos = [] if fotos["base"] == fotos["head"] else ["la foto del ciclo difiere"]
    escenarios = sum(len(f) for f in fotos["head"].values())
    if not escenarios:
        rojos.append("la foto esta vacia")
    return rojos, [f"- escenarios en la foto: {escenarios}"]


def solas_en_base(base: Path, ids: list[str], destino: Path) -> dict[str, int]:
    """Repite cada prueba sola en la base hasta 10 veces y para en la primera falla.

    Devuelve las que fallaron, con el numero de la pasada: son inestables de la base.
    """
    inestables: dict[str, int] = {}
    if not ids:
        return inestables
    with Postgres() as dsn:
        for n, prueba in enumerate(ids):
            for pasada in range(1, 11):
                r = pytest(base, [prueba], destino / f"sola{n}-{pasada}.json", dsn, {})
                if r.get(prueba, {}).get("estado") == "falla":
                    inestables[prueba] = pasada
                    break
    return inestables


def paso_bateria(base: Path, head: Path, destino: Path, args) -> tuple[list, list]:
    def bateria(tree, lado):
        r = en_tandas(tree, pruebas_de(tree, False), destino / f"bateria-{lado}", 4, {})
        return {t: p["estado"] for t, p in r.items()}

    b, de_cache = lado_base(args.base_sha, "bateria", lambda: bateria(base, "base"))
    h = bateria(head, "head")
    nuevas = [t for t, e in h.items() if e == "falla" and b.get(t) != "falla"]
    # Hay pruebas intermitentes (en Windows, el reloj de Python avanza a saltos y
    # queda detras del de Postgres): solo cuenta la que head falla en todas las
    # vueltas y la base pasa en todas.
    halladas = list(nuevas)
    for vuelta in range(3):
        ids = [t for t in nuevas if "::" in t][:100]
        if not ids:
            break
        with ThreadPoolExecutor(2) as hilos:
            otra_h, otra_b = (
                f.result()
                for f in [
                    hilos.submit(en_tandas, t, i, destino / f"bateria-repite-{n}{vuelta}", 1, {})
                    for t, i, n in (
                        (head, ids, "head"),
                        (base, [t for t in ids if t in b], "base"),
                    )
                ]
            )
        nuevas = [
            t
            for t in nuevas
            if otra_h.get(t, {}).get("estado", "falla") == "falla"
            and otra_b.get(t, {}).get("estado") != "falla"
        ]
    descartadas = [t for t in halladas if t not in nuevas]
    # Las que siguen rojas tras las 3 vueltas (head 4 de 4) se miden solas en la base.
    inestables = solas_en_base(
        base, [t for t in nuevas if "::" in t and t in b][:100], destino / "bateria-sola"
    )
    nuevas = [t for t in nuevas if t not in inestables]
    rojos = (
        [f"{len(nuevas)} fallas que la base no tiene ni repetida sola: {nuevas[:10]}"]
        if nuevas
        else []
    )
    if not h:
        rojos.append("no corrio ninguna prueba")
    faltan = sorted(t for t in b if t not in h)
    conteo = {e: list(h.values()).count(e) for e in ("ok", "falla", "saltada")}
    previas = sum(1 for e in b.values() if e == "falla")
    return rojos, [
        f"- head: {json.dumps(conteo)}; fallas en la base: {previas}"
        f" (base {'de cache' if de_cache else 'corrida'}); intermitentes descartadas al repetir:"
        f" {len(descartadas)} {descartadas}",
        f"- inestables en la base (no cuentan): {len(inestables)}",
        *(
            f"  - {t}: la base sola fallo en la pasada {k} de 10; head fallo 4 de 4"
            for t, k in inestables.items()
        ),
        f"- pruebas de la base que faltan en head: {len(faltan)} {faltan}",
    ]


def main() -> int:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--base", required=True)
    args.add_argument("--head", default="HEAD")
    args.add_argument("--pasos", default=",".join(PASOS))
    args.add_argument("--siembra", action="store_true")
    args = args.parse_args()
    pedidos = [PASOS[int(p) - 1] if p.isdigit() else p for p in args.pasos.split(",")]
    if args.siembra:
        # Un paso pide todas sus siembras; `llamadas:literal` pide solo esa.
        pedidos = [s for s in SIEMBRAS if s in pedidos or s.split(":")[0] in pedidos]
    args.base_sha = git("rev-parse", f"{args.base}^{{commit}}")
    args.head_sha = git("rev-parse", f"{args.head}^{{commit}}")
    destino = (
        TRABAJO / f"{args.base_sha[:8]}-{args.head_sha[:8]}{'-siembra' if args.siembra else ''}"
    )
    destino.mkdir(parents=True, exist_ok=True)

    def paso(nombre: str):
        inicio = time.monotonic()
        # Con siembra hay dos del paso 3: cada una con su arbol y sus salidas.
        etiqueta = nombre.replace(":", "-")
        salidas = destino / etiqueta if args.siembra else destino
        salidas.mkdir(exist_ok=True)
        try:
            # Arbol propio por paso: corren a la vez.
            base = arbol(args.base_sha, f"-{etiqueta}")
            head = (
                siembra(args.head_sha, nombre)
                if args.siembra
                else arbol(args.head_sha, f"-{etiqueta}-head")
            )
            funcion = globals()[f"paso_{nombre.split(':')[0]}"]
            rojos, lineas = funcion(base, head, salidas, args)
        except Exception as exc:  # noqa: BLE001 - un paso que no corre es rojo
            # El traceback completo queda aparte; al resumen solo va la ultima linea.
            (salidas / f"{etiqueta}.error.txt").write_text(str(exc), encoding="utf-8")
            ultima = str(exc).strip().splitlines()[-1]
            rojos, lineas = (
                [f"no corrio ({type(exc).__name__}): ver {etiqueta}.error.txt: {ultima}"],
                [],
            )
        return nombre, rojos, lineas, time.monotonic() - inicio

    with ThreadPoolExecutor(len(pedidos)) as hilos:
        hechos = list(hilos.map(paso, pedidos))
    texto = [f"# Conducta identica: {args.base_sha[:8]} contra {args.head_sha[:8]}", ""]
    if args.siembra:
        texto += ["Con un error sembrado en head por paso: cada paso tiene que salir en rojo.", ""]
    for nombre, rojos, lineas, segundos in hechos:
        estado = "ROJO" if rojos else "VERDE"
        texto += [
            f"## {PASOS.index(nombre.split(':')[0]) + 1}. {nombre}: {estado} ({segundos:.0f} s)"
        ]
        texto += [f"- ROJO: {r[:600]}" for r in rojos] + lineas + [""]
    (destino / "resumen.md").write_text("\n".join(texto), encoding="utf-8")
    print("\n".join(texto))
    print(f"salidas: {destino}")
    if args.siembra:
        # Un paso que no corrio no cuenta como error detectado.
        detectados = [r for _, r, _, _ in hechos if r and not r[0].startswith("no corrio")]
        print(f"SIEMBRA: {len(detectados)}/{len(hechos)} en rojo")
        return 1 if hechos and len(detectados) == len(hechos) else 2
    return 1 if any(rojos for _, rojos, _, _ in hechos) else 0


if __name__ == "__main__":
    sys.exit(main())
