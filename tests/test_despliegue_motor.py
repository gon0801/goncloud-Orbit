"""B.5 de AUTO-03: instalar y deshacer en maquinas desechables con los scripts reales.

Corre `tools/despliegue/{desplegar,checklist,rollback}.sh` y `tools/auto03/sonda.sh` con
ORBIT_SIMULACION=1 contra una base desechable con el prefijo 0001..0075 (sin la 0011 ni las
reversas, como tests/test_schema_docs.py) y un servidor que es un directorio temporal. `ssh`
falso corre el comando remoto en local; `docker` falso registra sus argumentos y emula el CLI
`productos-modo` escribiendo `config_version`; `curl` falso contesta /health. Los cortes son
`kill -9` de la corrida en el paso nombrado por ORBIT_SIM_CORTE, despues de cambiar estado.

Los escenarios (a)-(n) son los de docs/evidencia/auto-03/plan/modelo-despliegue/modelo.py con
el mismo repo E -> Gm -> Fm -> F2 (Fm enciende la meta y trae la receta 0076..0093 con sus
reversas, mas la de prueba: el delta que la base deja pendiente, con 0083-0090 porque 0092 lee
v_ledger_cargo y sin la 0091 porque solo toca config, asi cada bloque nuevo queda cubierto).
(o)-(v) son de esta prueba.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo
from test_schema import _postgres_obligatorio_ausente, _test_dsn

from tests.helpers.pg import migraciones_canonicas

ROOT = Path(__file__).resolve().parents[1]
HERRAMIENTAS = ("bash", "git", "psql", "pg_dump", "flock", "md5sum", "tar")


def _numero(ruta: Path) -> int:
    """Numero de la migracion, el umbral con el que se corta la base y la receta."""
    return int(ruta.name[:4])


def _falta_herramienta() -> str | None:
    falta = next((h for h in HERRAMIENTAS if shutil.which(h) is None), None)
    if falta and "CI" in os.environ:
        raise RuntimeError(f"CI definida pero sin {falta}: B.5 desapareceria en silencio")
    return falta


pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente() or _falta_herramienta() is not None,
    reason="sin Postgres utilizable o sin bash/git/psql/pg_dump/flock en el PATH",
)

LIVE = {"ads_producto_meta_amazon_mx": "live", "ads_producto_meta_amazon_us": "live"}
SHADOW = {"ads_producto_meta_amazon_mx": "shadow", "ads_producto_meta_amazon_us": "shadow"}
# La base es el prefijo 0001..0075. Fm trae la receta 0076..0093 con sus reversas,
# el delta que la base deja pendiente: incluye 0083-0090 porque 0092 lee
# v_ledger_cargo (0086). La 0091 se omite a proposito: solo toca config y su reversa
# reintroduce precio_cap_*, un estado que no existe en 0075 y romperia la igualdad
# tras el rollback. La 0094 en adelante no entra en el delta: la base no la aplica
# (prefijo legal) y su cadena expone defectos de sonda fuera de este bloque.
PRIMERA_RECETA = 76
ULTIMA_RECETA = 93
OMITIDAS_RECETA = frozenset({91})
CORTADO = -9

MIGRACION_PRUEBA = """-- sonda-aplicada: SELECT to_regclass('public.auto03_prueba') IS NOT NULL
CREATE TABLE public.auto03_prueba (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nota TEXT NOT NULL CHECK (nota <> '')
);
ALTER TABLE public.config_version ADD COLUMN auto03_prueba_col TEXT;
CREATE TRIGGER auto03_prueba_inmutable BEFORE UPDATE OR DELETE ON public.auto03_prueba
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
GRANT SELECT ON public.auto03_prueba TO app_read;
"""
REVERSA_PRUEBA = """DROP TABLE public.auto03_prueba;
ALTER TABLE public.config_version DROP COLUMN auto03_prueba_col;
"""

SSH = """#!/usr/bin/env bash
COMANDO=$*
anota_evento() {
  case "$COMANDO" in
    *"$1"*"ultimo.env"*) printf '%s\\n' "$2" >> "$ORBIT_FAKE_CTL/eventos.log" ;;
  esac
}
if [ -n "${ORBIT_FAKE_CTL:-}" ]; then
  printf '%s\\n' "$COMANDO" >> "$ORBIT_FAKE_CTL/ssh.log"
  anota_evento 'CRON_ARCHIVO=' DIARIO:CRON_ARCHIVO
  anota_evento 'CRON=orbit' DIARIO:CRON=orbit
fi
[ -f "$ORBIT_FAKE_CTL/ssh_falla" ] && { echo "ssh falso: falla" >&2; exit 255; }
if [ -f "$ORBIT_FAKE_CTL/ssh_falla_presente" ]; then
  case "$*" in *"bash -s -- presente"*) echo "ssh falso: sin lectura" >&2; exit 255 ;; esac
fi
if [ -f "$ORBIT_FAKE_CTL/ssh_falla_ultimo" ] && [ -f "$ORBIT_FAKE_CTL/guardas_leidas" ]; then
  case "$*" in
    *"cat "*/despliegue/ultimo.env*) echo "ssh falso: diario ilegible" >&2; exit 255 ;;
  esac
fi
while [ $# -gt 0 ]; do case "$1" in -n | -T) shift ;; -o) shift 2 ;; *) break ;; esac; done
shift
case "$*" in
  *"echo CANDADO"*)
    if [ -f "$ORBIT_FAKE_CTL/candado_setsid" ]; then
      echo $$ > "$ORBIT_FAKE_CTL/candado.pid"
      # setsid no existe en macOS; os.setsid hace lo mismo en Linux y en la Mac.
      exec python3 -c 'import os,sys;os.setsid();os.execvp("bash",["bash","-c",sys.argv[1]])' "$*"
    fi ;;
esac
exec bash -c "$*"
"""

DOCKER = """#!/usr/bin/env bash
C=$ORBIT_FAKE_CTL
echo "docker $*" >> "$C/docker.log"
case "$1" in
  top)
    # Despues del build: el contenedor parado se tolera y un error distinto aborta; antes del
    # build el paso 1 sigue leyendo el top normal.
    if [ -f "$C/top_parado" ] && [ -f "$C/arranque" ]; then
      echo "Error response from daemon: Container abc is not running" >&2; exit 1
    fi
    if [ -f "$C/top_error" ] && [ -f "$C/arranque" ]; then
      echo "Error response from daemon: boom" >&2; exit 1
    fi
    if [ -f "$C/top" ]; then cat "$C/top"
    else printf 'UID PID CMD\\n10001 1 uvicorn app.main:app\\n'; fi ;;
  compose)
    dir=""
    sub=""
    while [ $# -gt 0 ]; do
      [ "$1" = --project-directory ] && dir=$2
      case "$1" in build | up) sub=$1 ;; esac
      shift
    done
    if [ "$sub" = build ]; then
      (cd "$dir" && find app -type f | LC_ALL=C sort | xargs md5sum) > "$C/compose-md5.txt"
    fi
    touch "$C/arranque"
    # Un trabajo que arranca durante el build: la guarda del paso 5 tiene que verlo.
    if [ "$sub" = build ] && [ -f "$C/cli_vivo" ]; then
      printf 'UID PID CMD\\n10001 9 python -m app.cli cycle\\n' > "$C/top"
    fi ;;
  exec)
    case "$*" in
      *productos-modo*)
        if [ -f "$C/barrera" ]; then
          touch "$C/barrera.llego"
          while [ -f "$C/barrera" ]; do sleep 0.2; done
        fi
        set -- $*
        while [ $# -gt 0 ]; do
          case "$1" in
            --platform) plat=$2 ;;
            --meta | --pausa) tipo=${1#--}; val=$2 ;;
          esac
          shift
        done
        k="ads_producto_${tipo}_${plat}"
        expr="s || jsonb_build_object('$k', '$val')"
        [ "$val" = off ] && expr="s - '$k'"
        psql "$ORBIT_SIM_DSN" -X -q -v ON_ERROR_STOP=1 -c "
          INSERT INTO config_version (label, settings)
          SELECT 'productos-modo falso', $expr
            FROM (SELECT coalesce((SELECT settings FROM config_version ORDER BY id DESC LIMIT 1),
                                  '{}'::jsonb) AS s) v
           WHERE ($expr) IS DISTINCT FROM s" ;;
      *auto03_verifica*) ;;
      *) echo "docker falso: exec inesperado: $*" >&2; exit 99 ;;
    esac ;;
  *) echo "docker falso: inesperado: $*" >&2; exit 99 ;;
esac
"""

CURL = """#!/usr/bin/env bash
C=$ORBIT_FAKE_CTL
etiqueta=$(cat "$ORBIT_SIM_SRV/app/etiqueta.txt")
if [ -f "$C/inestable" ] && [ "$(cat "$C/inestable")" = "$etiqueta" ]; then
  if [ -f "$C/arranque" ]; then rm -f "$C/arranque"; printf 200; else printf 500; fi
else
  printf 200
fi
"""

PSQL = """#!/usr/bin/env bash
case " $* " in *" -c "*) exec "$ORBIT_REAL_PSQL" "$@" ;; esac
sql=$(cat)
case "$sql" in
  *"optimizer_cycle"*"status = 'running'"*) touch "$ORBIT_FAKE_CTL/guardas_leidas" ;;
esac
if [ -f "$ORBIT_FAKE_CTL/psql_falla_vigente" ]; then
  case "$sql" in *"settings ->>"*) echo "psql falso: falla la lectura vigente" >&2; exit 2 ;; esac
fi
printf '%s\\n' "$sql" | "$ORBIT_REAL_PSQL" "$@"
"""

CRONTAB = """#!/usr/bin/env bash
F=${ORBIT_FAKE_CRONTAB:?crontab falso sin ORBIT_FAKE_CRONTAB}
[ "$1" = -u ] && shift 2
escribe() {
  [ -z "${ORBIT_FAKE_CTL:-}" ] && return 0
  printf '%s\\n' ESCRITURA >> "$ORBIT_FAKE_CTL/eventos.log"
}
case "$1" in
  -l) [ -f "$F" ] || { echo "no crontab" >&2; exit 1; }; cat "$F" ;;
  -) escribe; cat > "$F" ;;
  *) escribe; cp "$1" "$F" ;;
esac
"""

CRONTAB_GON = (
    'MAILTO=""\n'
    "# === Orbit reputacion (REPUTACION 01 / A.7) ===\n"
    "0 9 * * * docker exec orbit-app-1 python -m app.cli reputacion alertas\n"
    "# === Orbit (ORBIT 03 / 4.2; tabla de horarios ingesta-01 A.4) ===\n"
    "# job_key=jev-senales  JEV ADS 02 S.4\n"
    "30 9,21 * * * docker exec orbit-app-1 python -m app.cli jev-senales --aplicar\n"
    "# job_key=ads-salud\n"
    "*/10 10-12 * * * docker exec orbit-app-1 python -m app.cli ads-salud\n"
)
LINEAS_VIGIA = (
    "# job_key=jev-vigia  CLARIDAD 01 B.5: avisa si Jev no corre hace mas de 13 h\n"
    '0 11 * * * /usr/local/bin/cron-avisa --nombre "Vigía de JEV" --cada 24 --'
    " docker exec orbit-app-1 python -m app.cli jev-vigia"
    " >> /mnt/data/appdata/orbit/logs/jev-vigia.log 2>&1\n"
)


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "b5",
        "GIT_AUTHOR_EMAIL": "b5@x",
        "GIT_COMMITTER_NAME": "b5",
        "GIT_COMMITTER_EMAIL": "b5@x",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _commit(repo: Path, etiqueta: str, archivos: dict[str, str]) -> None:
    for ruta, texto in archivos.items():
        (repo / ruta).parent.mkdir(parents=True, exist_ok=True)
        (repo / ruta).write_text(texto, encoding="utf-8", newline="\n")
    (repo / "app/etiqueta.txt").write_text(etiqueta + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", etiqueta)
    _git(repo, "tag", etiqueta)


def _interruptores(valores: dict[str, str]) -> str:
    return "".join(f"{k}={v}\n" for k, v in sorted(valores.items()))


def _crea_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    base = [
        "Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "tools/auto03/sonda.sh",
        "tools/auto03/sondas/base.sql",
        *(
            f"tools/despliegue/{n}"
            for n in ("comun.sh", "desplegar.sh", "checklist.sh", "rollback.sh")
        ),
    ]
    base += [
        ln.split()[1]
        for ln in (ROOT / "Dockerfile").read_text().splitlines()
        if ln.startswith("COPY tools/")
    ]
    for ruta in base:
        (repo / ruta).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / ruta, repo / ruta)
    (repo / "app/__init__.py").parent.mkdir(parents=True)
    (repo / "app/__init__.py").write_text("")
    inter = "tools/despliegue/interruptores.env"
    _commit(repo, "E", {inter: _interruptores(SHADOW)})
    _commit(repo, "Gm", {})
    reales = {
        f"migrations/{p.name}": p.read_text(encoding="utf-8")
        for p in sorted((ROOT / "migrations").glob("*.sql"))
        if PRIMERA_RECETA <= _numero(p) <= ULTIMA_RECETA and _numero(p) not in OMITIDAS_RECETA
    }
    _commit(
        repo,
        "Fm",
        {
            inter: _interruptores(LIVE),
            **reales,
            "migrations/9001_auto03_prueba.sql": MIGRACION_PRUEBA,
            "migrations/9001_reversa_auto03_prueba.sql": REVERSA_PRUEBA,
        },
    )
    _commit(repo, "F2", {})
    _commit(repo, "F3", {inter: ""})
    ramas = {
        "SinCabecera": {
            "migrations/9002_auto03_sin.sql": "SELECT 1;\n",
            "migrations/9002_reversa_auto03_sin.sql": "SELECT 1;\n",
        },
        "SondaVacia": {
            "migrations/9003_auto03_vacia.sql": "-- sonda-aplicada: SELECT true WHERE false\n",
            "migrations/9003_reversa_auto03_vacia.sql": "SELECT 1;\n",
        },
        "Revienta": {
            "migrations/9004_auto03_revienta.sql": "-- sonda-aplicada: "
            "SELECT to_regclass('public.auto03_revienta') IS NOT NULL\n"
            "CREATE TABLE public.auto03_revienta (id INT PRIMARY KEY);\n"
            "INSERT INTO public.auto03_revienta VALUES (1), (1);\n",
            "migrations/9004_reversa_auto03_revienta.sql": "DROP TABLE public.auto03_revienta;\n",
        },
        "PausaLive": {inter: "ads_producto_pausa_amazon_mx=live\n"},
        "ConCronOrbit": {
            "tools/despliegue/cron_orbit.sh": (ROOT / "tools/despliegue/cron_orbit.sh").read_text(
                encoding="utf-8"
            ),
            "tools/despliegue/crontab-orbit.txt": (
                ROOT / "tools/despliegue/crontab-orbit.txt"
            ).read_text(encoding="utf-8"),
        },
        "ConRefresco": {
            "tools/refresh_estimacion.sh": (ROOT / "tools/refresh_estimacion.sh").read_text(
                encoding="utf-8"
            )
        },
        "ConPiloto": {
            "docs/evidencia/auto-05/medicion/piloto.json": (
                ROOT / "docs/evidencia/auto-05/medicion/piloto.json"
            ).read_text(encoding="utf-8")
        },
        "ConTransaccion": {
            "migrations/9005_auto03_tx.sql": "-- sonda-aplicada: "
            "SELECT to_regclass('public.auto03_tx') IS NOT NULL\n"
            "BEGIN;\nCREATE TABLE public.auto03_tx (id INT PRIMARY KEY);\nCOMMIT;\n"
            "INSERT INTO public.auto03_tx VALUES (1), (1);\n",
            "migrations/9005_reversa_auto03_tx.sql": "DROP TABLE public.auto03_tx;\n",
        },
    }
    for nombre, archivos in ramas.items():
        _git(repo, "checkout", "-q", "-b", nombre.lower(), "E")
        _commit(repo, nombre, archivos)
    _git(repo, "checkout", "-q", "-b", "concronorbit2", "ConCronOrbit")
    canon_nuevo = (
        (ROOT / "tools/despliegue/crontab-orbit.txt")
        .read_text(encoding="utf-8")
        .replace("*/10 10-12", "*/15 10-12", 1)
    )
    _commit(repo, "ConCronOrbit2", {"tools/despliegue/crontab-orbit.txt": canon_nuevo})
    _git(repo, "checkout", "-q", "master")


@pytest.fixture(scope="module")
def banco():
    raiz = Path(tempfile.mkdtemp(prefix="auto03-b5-"))
    dsn = _test_dsn()
    plantilla = f"auto03_b5_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}"
    admin = psycopg.connect(dsn, autocommit=True)
    try:
        _crea_repo(raiz / "repo")
        bin_ = raiz / "bin"
        bin_.mkdir()
        falsos = {"ssh": SSH, "docker": DOCKER, "curl": CURL, "psql": PSQL, "crontab": CRONTAB}
        for nombre, texto in falsos.items():
            (bin_ / nombre).write_text(texto, encoding="utf-8", newline="\n")
            (bin_ / nombre).chmod(0o755)
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(plantilla)))
        with psycopg.connect(dsn, dbname=plantilla, autocommit=True) as conn:
            conn.execute("SET TIME ZONE 'UTC'")
            for ruta in migraciones_canonicas():
                if _numero(ruta) >= PRIMERA_RECETA:
                    break
                conn.execute(ruta.read_text(encoding="utf-8"))
            columnas = {
                fila[0]
                for fila in conn.execute(
                    "SELECT table_name || '.' || column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'v_cambio_bid'"
                )
            }
            assert ("v_cambio_bid.episodio_id" in columnas) == (
                conn.execute(
                    "SELECT to_regclass('public.temporada_episodio') IS NOT NULL"
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO config_version (label, settings) VALUES ('b5', %s)",
                (json.dumps(SHADOW),),
            )
        yield {
            "raiz": raiz,
            "admin": admin,
            "plantilla": plantilla,
            "dsn": dsn,
            "real_psql": shutil.which("psql"),
        }
    finally:
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(plantilla))
        )
        admin.close()
        shutil.rmtree(raiz, ignore_errors=True)


class Servidor:
    """Un servidor desechable (directorio + base) con el codigo de E desplegado."""

    def __init__(self, banco, nombre: str):
        self.b = banco
        self.repo = banco["raiz"] / "repo"
        self.srv = banco["raiz"] / nombre / "srv"
        self.ctl = banco["raiz"] / nombre / "ctl"
        self.ctl.mkdir(parents=True)
        (self.srv / "despliegue").mkdir(parents=True)
        self.db = f"{banco['plantilla']}_{nombre}"
        banco["admin"].execute(
            pgsql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                pgsql.Identifier(self.db), pgsql.Identifier(banco["plantilla"])
            )
        )
        self.dsn = make_conninfo(banco["dsn"], dbname=self.db)
        archivo = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "archive",
                "E",
                "app",
                "Dockerfile",
                ".dockerignore",
                "pyproject.toml",
                "uv.lock",
                "tools",
            ],
            check=True,
            capture_output=True,
        ).stdout
        subprocess.run(["tar", "-xf", "-", "-C", str(self.srv)], input=archivo, check=True)
        (self.srv / "tools/solo_servidor.sh").write_text("echo servidor\n")
        (self.srv / "docker-compose.yml").write_text("services: {}\n")
        (self.srv / "despliegue/sha").write_text(self.rev("E") + "\n")
        self.iniciados: set[str] = set()

    def cierra(self):
        self.b["admin"].execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(self.db))
        )

    def rev(self, tag: str) -> str:
        return _git(self.repo, "rev-parse", tag)

    def entorno(self, **extra: str) -> dict:
        env = {
            **os.environ,
            "PATH": f"{self.b['raiz'] / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "ORBIT_SIMULACION": "1",
            "ORBIT_SIM_SRV": str(self.srv),
            "ORBIT_SIM_DSN": self.dsn,
            "ORBIT_FAKE_CTL": str(self.ctl),
            "ORBIT_REAL_PSQL": self.b["real_psql"],
            "ORBIT_FAKE_CRONTAB": str(self.ctl / "crontab"),
            "AUTO03_ESPERA_S": "20",
        }
        env.pop("ORBIT_SIM_CORTE", None)
        env.update(extra)
        return env

    def corre(self, script: str, tag: str, *args: str, **extra: str) -> subprocess.CompletedProcess:
        r = subprocess.run(
            ["bash", str(self.repo / script), *args],
            cwd=self.repo,
            text=True,
            capture_output=True,
            timeout=300,
            env=self.entorno(MOTOR_SHA=self.rev(tag), **extra),
        )
        print(f"### {script} {tag} {args} {extra} -> {r.returncode}\n{r.stdout}{r.stderr}")
        return r

    def desplegar(self, tag, *args, **extra):
        return self.corre("tools/despliegue/desplegar.sh", tag, *args, **extra)

    def checklist(self, tag, **extra):
        return self.corre("tools/despliegue/checklist.sh", tag, **extra)

    def rollback(self, tag, **extra):
        return self.corre("tools/despliegue/rollback.sh", tag, **extra)

    def motor(self, tag, *, corte=None, corte_rb=None, muere_antes_rb=False, **extra) -> str:
        """El ciclo del motor (motor/effects.py, Deploy): desplegar y checklist; con 75 no corre
        rollback ("reintenta luego"); con otra falla, rollback."""
        sha = self.rev(tag)
        if sha in self.iniciados and self.checklist(tag).returncode == 0:
            return "ya_estaba"
        self.iniciados.add(sha)
        d = self.desplegar(tag, **({"ORBIT_SIM_CORTE": corte} if corte else {}), **extra)
        if d.returncode == CORTADO:
            return "cortado"
        if d.returncode == 75:
            return "reintenta"
        if d.returncode == 0 and self.checklist(tag).returncode == 0:
            return "ok"
        if muere_antes_rb:
            return "cortado"
        r = self.rollback(tag, **({"ORBIT_SIM_CORTE": corte_rb} if corte_rb else {}), **extra)
        if r.returncode == CORTADO:
            return "cortado"
        return f"fallo_{d.returncode}"

    def sql(self, consulta: str, *params):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cur = conn.execute(consulta, params or None)
            return cur.fetchall() if cur.description else []

    def config(self) -> dict:
        return self.sql("SELECT settings FROM config_version ORDER BY id DESC LIMIT 1")[0][0]

    def pon_config(self, settings: dict) -> None:
        self.sql(
            "INSERT INTO config_version (label, settings) VALUES ('b5 a mano', %s)",
            json.dumps(settings),
        )

    def sha_srv(self) -> str:
        p = self.srv / "despliegue/sha"
        return p.read_text().strip() if p.exists() else ""

    def ultimo(self) -> list[str]:
        p = self.srv / "despliegue/ultimo.env"
        return p.read_text().splitlines() if p.exists() else []

    def estado_diario(self) -> str:
        return [ln for ln in self.ultimo() if ln.startswith("ESTADO=")][-1].split("=", 1)[1]

    def estado(self):
        return (self.sha_srv(), (self.srv / "app/etiqueta.txt").read_text().strip(), self.config())

    def huella_esquema(self):
        return self.sql("""
            SELECT 'col', table_name || '.' || column_name || ':' || data_type
              FROM information_schema.columns WHERE table_schema = 'public'
            UNION ALL SELECT 'con', conrelid::regclass::text || '.' || conname || ':'
                   || pg_get_constraintdef(oid)
              FROM pg_constraint WHERE connamespace = 'public'::regnamespace
            UNION ALL SELECT 'trg', tgrelid::regclass::text || '.' || tgname
              FROM pg_trigger WHERE NOT tgisinternal
            UNION ALL SELECT 'acl', table_name || ':' || grantee || ':' || privilege_type
              FROM information_schema.role_table_grants WHERE table_schema = 'public'
            ORDER BY 1, 2""")

    def huella_srv(self) -> str:
        h = hashlib.md5()
        for p in sorted(self.srv.rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(self.srv)).encode() + b"\0" + p.read_bytes())
        return h.hexdigest()

    def md5_git(self, tag: str, ruta: str) -> str:
        blob = subprocess.run(
            ["git", "-C", str(self.repo), "show", f"{tag}:{ruta}"], check=True, capture_output=True
        ).stdout
        return hashlib.md5(blob).hexdigest()


_NUMERO = itertools.count()


@pytest.fixture
def s(banco):
    servidor = Servidor(banco, f"s{next(_NUMERO)}")
    yield servidor
    servidor.cierra()


def _inicial(s: Servidor):
    return s.estado(), s.huella_esquema()


def test_a_despliegue_completo_y_checklist_verde(s):
    assert s.motor("Fm") == "ok"
    assert s.sql("SELECT to_regclass('public.auto03_prueba') IS NOT NULL")[0][0] is True
    assert "MIGRACION=0081_orbit07_proteccion_venta.sql" in s.ultimo()
    assert s.sql("SELECT to_regclass('public.proteccion_venta_reciente') IS NOT NULL")[0][0] is True
    assert (
        s.sql(
            "SELECT pg_get_constraintdef(oid) LIKE '%espera_proteccion%'"
            " FROM pg_constraint WHERE conname = 'decision_sin_aplicar_motivo_check'"
        )[0][0]
        is True
    )
    assert s.estado() == (s.rev("Fm"), "Fm", LIVE)
    assert s.estado_diario() == "verificado"
    compose = (s.ctl / "docker.log").read_text()
    proyecto = f"-p orbit --project-directory {s.srv} -f {s.srv}/docker-compose.yml"
    assert f"compose {proyecto} build app" in compose
    assert f"compose {proyecto} up -d --no-deps --no-build app" in compose
    assert (
        f"{s.md5_git('Fm', 'app/etiqueta.txt')}  app/etiqueta.txt"
        in (s.ctl / "compose-md5.txt").read_text()
    )
    assert (s.srv / "tools/solo_servidor.sh").exists()


def test_b_checklist_rojo_con_migracion_pendiente_o_clave_distinta(s):
    assert s.motor("Fm") == "ok"
    s.sql(REVERSA_PRUEBA)
    assert s.checklist("Fm").returncode != 0
    s.sql(MIGRACION_PRUEBA)
    assert s.checklist("Fm").returncode == 0
    s.pon_config({**LIVE, "ads_producto_meta_amazon_us": "shadow"})
    assert s.checklist("Fm").returncode != 0


def test_c_h_rollback_deja_todo_igual_y_el_sha_siguiente_reaplica(s):
    inicial = _inicial(s)
    (s.ctl / "inestable").write_text("Fm")
    assert s.motor("Fm") == "fallo_0"
    assert _inicial(s) == inicial
    assert s.estado_diario() == "revertido"
    assert s.sha_srv() == s.rev("E")
    assert s.motor("F2") == "ok"
    assert s.estado() == (s.rev("F2"), "F2", LIVE)


def test_d_rollback_no_toca_otro_sha_ni_abortado(s):
    inicial = _inicial(s)
    for diario in (
        f"MOTOR_SHA={s.rev('F2')}\nESTADO=desplegado\nSHA_PREVIO={s.rev('E')}\n"
        "CODIGO=predeploy-x\nCLAVE=ads_producto_meta_amazon_mx:\n",
        f"MOTOR_SHA={s.rev('Fm')}\nESTADO=guardas\nSHA_PREVIO={s.rev('E')}\n"
        "ESTADO=abortado_sin_cambios\n",
    ):
        (s.srv / "despliegue/ultimo.env").write_text(diario)
        r = s.rollback("Fm")
        assert r.returncode == 0, r.stdout + r.stderr
        assert (s.srv / "despliegue/ultimo.env").read_text() == diario
        assert _inicial(s) == inicial


def test_e_guarda_ocupada_sale_75_sin_cambiar_nada(s):
    inicial = _inicial(s)
    (s.ctl / "top").write_text(
        "UID PID CMD\n10001 9 python -m app.cli cycle --platform amazon_mx\n"
    )
    r = s.desplegar("Fm", AUTO03_ESPERA_S="1")
    assert r.returncode == 75, r.stdout + r.stderr
    assert s.estado_diario() == "abortado_sin_cambios"
    assert _inicial(s) == inicial
    assert not (s.ctl / "compose-md5.txt").exists()


def test_f_sonda(s):
    sondas = s.repo / "tools/auto03/sondas"
    casos = {
        "b5_ok": ("SELECT 't|uno'; SELECT 't|dos';", 0),
        "b5_f": ("SELECT 't|uno'; SELECT 'f|dos';", 1),
        "b5_vacia": ("SELECT 't|x' WHERE false;", 1),
        "b5_error": ("SELECT 1/0;", 1),
    }
    try:
        for nombre, (texto, esperado) in casos.items():
            (sondas / f"{nombre}.sql").write_text(texto)
            r = s.corre("tools/auto03/sonda.sh", "E", nombre)
            assert (r.returncode != 0) == bool(esperado), (nombre, r.stdout, r.stderr)
        assert s.corre("tools/auto03/sonda.sh", "E", "base").returncode == 1
        s.pon_config({})
        assert s.corre("tools/auto03/sonda.sh", "E", "base").returncode == 0
        (s.ctl / "ssh_falla").touch()
        assert s.corre("tools/auto03/sonda.sh", "E", "b5_ok", ORBIT_SIMULACION="0").returncode != 0
    finally:
        for nombre in casos:
            (sondas / f"{nombre}.sql").unlink(missing_ok=True)


def test_g_migracion_sin_cabecera_hace_fallar_desplegar(s):
    inicial = _inicial(s)
    r = s.desplegar("SinCabecera")
    assert r.returncode == 1 and "sonda-aplicada" in r.stderr
    assert _inicial(s) == inicial and s.ultimo() == []


def test_i_sha_contenido_no_cambia_claves(s):
    assert s.motor("Fm") == "ok"
    s.pon_config(SHADOW)
    r = s.desplegar("Gm")
    assert r.returncode == 0 and s.estado_diario() == "sin_cambios"
    assert s.checklist("Gm").returncode == 0
    assert s.estado() == (s.rev("Fm"), "Fm", SHADOW)


@pytest.mark.parametrize("corte", ["5", "6"])
def test_j_corte_y_reanudacion_aplica_todas_las_claves(s, corte):
    assert s.motor("Fm", corte=corte) == "cortado"
    assert s.sha_srv() == s.rev("Fm")
    assert s.config() == SHADOW if corte == "5" else s.config() not in (SHADOW, LIVE)
    assert s.motor("Fm") == "ok"
    assert s.estado() == (s.rev("Fm"), "Fm", LIVE)


@pytest.mark.parametrize("corte", ["5", "6"])
def test_j_corte_y_checklist_rojo_el_rollback_deja_todo_igual(s, corte):
    inicial = _inicial(s)
    assert s.motor("Fm", corte=corte) == "cortado"
    (s.ctl / "inestable").write_text("Fm")
    assert s.motor("Fm") == "fallo_0"
    assert _inicial(s) == inicial


def test_k_corte_tras_la_primera_clave_y_guarda_ocupada(s):
    inicial = _inicial(s)
    assert s.motor("Fm", corte="6") == "cortado"
    (s.ctl / "top").write_text("UID PID CMD\n10001 9 python -m app.cli ingest\n")
    assert s.motor("Fm", AUTO03_ESPERA_S="1", AUTO03_ESPERA_REVERSA_S="1") == "reintenta"
    estados = [ln for ln in s.ultimo() if ln.startswith("ESTADO=")]
    assert estados[-3:] == ["ESTADO=guardas_con_cambios", "ESTADO=revirtiendo", "ESTADO=revertido"]
    assert _inicial(s) == inicial
    (s.ctl / "top").unlink()
    assert s.motor("F2") == "ok"
    assert s.estado() == (s.rev("F2"), "F2", LIVE)


def test_k_guarda_ocupada_y_reversa_incompleta_sale_1_y_el_motor_la_termina(s):
    inicial = _inicial(s)
    assert s.motor("Fm", corte="6") == "cortado"
    (s.ctl / "top").write_text("UID PID CMD\n10001 9 python -m app.cli ingest\n")
    (s.ctl / "psql_falla_vigente").touch()
    assert s.motor("Fm", AUTO03_ESPERA_S="1", AUTO03_ESPERA_REVERSA_S="1") == "fallo_1"
    assert s.estado_diario() == "rollback_incompleto"
    assert s.desplegar("F2").returncode == 1
    (s.ctl / "psql_falla_vigente").unlink()
    assert s.rollback("Fm", AUTO03_ESPERA_REVERSA_S="1").returncode == 1
    assert _inicial(s) == inicial and s.estado_diario() == "revertido"


def test_l_muerte_a_media_copia_del_respaldo(s):
    inicial = _inicial(s)
    assert s.motor("Fm", corte="3a") == "cortado"
    assert not any(ln.startswith("CODIGO=") for ln in s.ultimo())
    assert list((s.srv / "despliegue").glob("predeploy-*.parcial"))
    (s.ctl / "inestable").write_text("Fm")
    assert s.motor("Fm") == "fallo_0"
    assert not list((s.srv / "despliegue").glob("predeploy-*.parcial"))
    assert _inicial(s) == inicial
    assert (s.srv / "tools/solo_servidor.sh").exists()


def test_m_corte_entre_checklist_rojo_y_rollback(s):
    inicial = _inicial(s)
    (s.ctl / "inestable").write_text("Fm")
    assert s.motor("Fm", muere_antes_rb=True) == "cortado"
    antes = s.ultimo()
    assert s.estado_diario() == "desplegado"
    assert s.motor("Fm") == "fallo_0"
    despues = s.ultimo()
    for clave in ("SHA_PREVIO=", "CODIGO=", "CLAVE="):
        assert [ln for ln in despues if ln.startswith(clave)] == [
            ln for ln in antes if ln.startswith(clave)
        ]
    assert _inicial(s) == inicial


def test_n_rollback_cortado_a_la_mitad(s):
    inicial = _inicial(s)
    (s.ctl / "inestable").write_text("Fm")
    assert s.motor("Fm", corte_rb="rb") == "cortado"
    assert s.estado() != inicial[0] and s.estado_diario() == "revirtiendo"
    diario = s.ultimo()
    r = s.desplegar("F2")
    assert r.returncode == 1 and s.ultimo() == diario
    assert s.motor("Fm") == "fallo_1"
    assert _inicial(s) == inicial and s.estado_diario() == "revertido"


def test_o_ensayo_no_escribe_y_falla_con_ssh_psql_o_sonda_vacia(s):
    inicial, huella = _inicial(s), s.huella_srv()
    r = s.desplegar("Fm", "--ensayo")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "migracion pendiente: 9001_auto03_prueba.sql" in r.stdout
    assert "clave que cambiaria: ads_producto_meta_amazon_mx" in r.stdout
    assert _inicial(s) == inicial and s.huella_srv() == huella
    assert not (s.ctl / "compose-md5.txt").exists()
    otro = make_conninfo(s.dsn, dbname="no_existe_b5")
    assert s.desplegar("Fm", "--ensayo", ORBIT_SIM_DSN=otro).returncode != 0
    assert s.desplegar("SondaVacia", "--ensayo").returncode != 0
    (s.ctl / "ssh_falla").touch()
    assert s.desplegar("Fm", "--ensayo").returncode != 0
    assert s.huella_srv() == huella


def test_p_candado_ocupado(s):
    (s.ctl / "inestable").write_text("Fm")
    assert s.desplegar("Fm").returncode == 0
    assert s.checklist("Fm").returncode == 1
    diario = (s.srv / "despliegue/ultimo.env").read_text()
    rival = subprocess.Popen(
        ["flock", str(s.srv / "despliegue/.lock"), "cat"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.5)
        t0 = time.monotonic()
        r = s.desplegar("F2", AUTO03_ESPERA_S="1")
        assert r.returncode == 75 and time.monotonic() - t0 < 20
        assert s.rollback("Fm", AUTO03_ESPERA_S="1").returncode == 75
        assert (s.srv / "despliegue/ultimo.env").read_text() == diario
        espera = subprocess.Popen(
            ["bash", str(s.repo / "tools/despliegue/rollback.sh")],
            cwd=s.repo,
            env=s.entorno(MOTOR_SHA=s.rev("Fm"), AUTO03_ESPERA_S="60"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(4)
        assert espera.poll() is None
        assert (s.srv / "despliegue/ultimo.env").read_text() == diario
    finally:
        rival.stdin.close()
        rival.wait(timeout=10)
    assert espera.wait(timeout=120) == 1
    assert s.estado_diario() == "revertido" and s.estado() == (s.rev("E"), "E", SHADOW)


def test_w_rollback_que_pierde_el_candado_no_sigue_cambiando(s):
    inicial = _inicial(s)
    assert s.motor("Fm") == "ok"
    (s.ctl / "candado_setsid").touch()
    (s.ctl / "barrera").touch()
    rb = subprocess.Popen(
        ["bash", str(s.repo / "tools/despliegue/rollback.sh")],
        cwd=s.repo,
        env=s.entorno(MOTOR_SHA=s.rev("Fm")),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    fin = time.monotonic() + 60
    while not (s.ctl / "barrera.llego").exists():
        assert rb.poll() is None and time.monotonic() < fin
        time.sleep(0.2)
    os.killpg(int((s.ctl / "candado.pid").read_text()), signal.SIGTERM)
    candado = str(s.srv / "despliegue/.lock")
    while subprocess.run(["flock", "-n", candado, "true"]).returncode != 0:
        assert time.monotonic() < fin
        time.sleep(0.2)
    (s.ctl / "barrera").unlink()
    salida = rb.communicate(timeout=120)[0]
    print(salida)
    assert rb.returncode == 1 and "se perdio la sesion ssh" in salida
    assert s.estado_diario() == "revirtiendo"
    assert s.estado() == (s.rev("Fm"), "Fm", {**LIVE, "ads_producto_meta_amazon_mx": "shadow"})
    assert s.sql("SELECT to_regclass('public.auto03_prueba') IS NOT NULL")[0][0] is True
    (s.ctl / "candado_setsid").unlink()
    assert s.rollback("Fm").returncode == 1
    assert _inicial(s) == inicial and s.estado_diario() == "revertido"


def test_q_vaciar_el_archivo_apaga_las_claves(s):
    assert s.motor("Fm") == "ok"
    assert s.motor("F3") == "ok"
    assert s.config() == {}
    s.pon_config({"ads_producto_meta_amazon_mx": "live"})
    assert s.checklist("F3").returncode == 1


def test_r_sin_sha_previo_converge_todo_el_archivo(s):
    (s.srv / "despliegue/sha").unlink()
    s.pon_config({})
    assert s.motor("Gm") == "ok"
    assert s.config() == SHADOW
    assert sorted(ln for ln in s.ultimo() if ln.startswith("CLAVE=")) == [
        "CLAVE=ads_producto_meta_amazon_mx:",
        "CLAVE=ads_producto_meta_amazon_us:",
    ]


def test_s_subir_a_live_verifica_cada_plataforma_completa(s):
    assert s.motor("Fm") == "ok"
    log = (s.ctl / "docker.log").read_text()
    for plat in ("amazon_mx", "amazon_us"):
        assert f"auto03_verifica evalua --platform {plat} --json /tmp/auto03-{plat}.json" in log
        assert f"productos-modo --platform {plat} --meta live" in log


def test_t_migracion_que_revienta_no_deja_nada(s):
    r = s.desplegar("Revienta")
    assert r.returncode not in (0, 75) and "duplicate key" in r.stderr
    assert s.sql("SELECT to_regclass('public.auto03_revienta')")[0][0] is None
    assert s.rollback("Revienta").returncode == 1
    assert s.estado() == (s.rev("E"), "E", SHADOW)


def test_t_migracion_con_transaccion_propia_no_entra(s):
    inicial = _inicial(s)
    r = s.desplegar("ConTransaccion")
    assert r.returncode == 1 and "control de transaccion" in r.stderr
    assert s.sql("SELECT to_regclass('public.auto03_tx')")[0][0] is None
    assert _inicial(s) == inicial and s.ultimo() == []


def test_u_lectura_vigente_fallida_no_anota_ni_muta(s):
    (s.ctl / "psql_falla_vigente").touch()
    r = s.desplegar("Fm")
    assert r.returncode == 1
    assert not any(ln.startswith("CLAVE=") for ln in s.ultimo())
    assert "productos-modo" not in (s.ctl / "docker.log").read_text()
    (s.ctl / "psql_falla_vigente").unlink()
    assert s.rollback("Fm").returncode == 1
    assert s.estado() == (s.rev("E"), "E", SHADOW)


def test_v_la_pausa_en_live_no_entra_por_el_archivo(s):
    inicial = _inicial(s)
    r = s.desplegar("PausaLive")
    assert r.returncode == 1 and "pausa" in r.stderr
    assert _inicial(s) == inicial and s.ultimo() == []


def test_meta_encendida_a_mano_antes_el_checklist_pasa(s):
    s.pon_config(LIVE)
    assert s.motor("Fm") == "ok"
    assert s.estado() == (s.rev("Fm"), "Fm", LIVE)


def test_apagado_manual_se_respeta(s):
    assert s.motor("Fm") == "ok"
    s.pon_config({"ads_producto_meta_amazon_us": "live"})
    assert s.motor("F2") == "ok"
    assert s.config() == {"ads_producto_meta_amazon_us": "live"}


def test_despliegue_no_activa_ni_pisa_la_seleccion_de_proteccion(s):
    """La seleccion de proteccion no viaja en interruptores.env: un despliegue
    no enciende v2 ni borra la seleccion explicita del operador."""
    assert s.motor("Fm") == "ok"
    assert "ads_proteccion_venta" not in s.config()
    s.pon_config({**LIVE, "ads_proteccion_venta": "proteccion_venta_v2"})
    assert s.motor("F2") == "ok"
    assert s.config().get("ads_proteccion_venta") == "proteccion_venta_v2"


def test_interruptores_del_repo_son_los_del_lector():
    """D.5: cada clave del estado deseado es un interruptor que lee
    productos.modos_desde_settings, con un valor que acepta."""
    from app.optimizer import productos

    claves = {
        productos.clave_modo(tipo, plataforma)
        for tipo in ("meta", "pausa")
        for plataforma in productos.PLATAFORMAS
    }
    texto = (ROOT / "tools/despliegue/interruptores.env").read_text(encoding="utf-8")
    deseado = dict(linea.split("=", 1) for linea in texto.splitlines() if linea.strip())
    assert deseado and set(deseado) <= claves
    for plataforma in productos.PLATAFORMAS:
        productos.modos_desde_settings(deseado, plataforma)


def test_auto05_piloto_se_instala_y_la_reversa_lo_retira_si_no_existia(s):
    ruta = s.srv / "docs/evidencia/auto-05/medicion/piloto.json"
    assert s.desplegar("ConPiloto").returncode == 0
    assert ruta.read_bytes() == (ROOT / "docs/evidencia/auto-05/medicion/piloto.json").read_bytes()
    assert s.rollback("ConPiloto").returncode == 1
    assert not ruta.exists()


def test_refresh_estimacion_desplegar_lo_instala_el_checklist_lo_exige_y_el_rollback_lo_restaura(s):
    """CLARIDAD 01 F: el cron de root corre $SRV/refresh_estimacion.sh, que antes se copiaba a
    mano. desplegar lo instala desde tools/, checklist exige que sea igual y la reversa deja la
    copia anterior byte por byte."""
    instalado = s.srv / "refresh_estimacion.sh"
    instalado.write_text("#!/bin/bash\necho viejo\n")
    instalado.chmod(0o755)

    assert s.desplegar("ConRefresco").returncode == 0
    assert instalado.read_bytes() == (ROOT / "tools/refresh_estimacion.sh").read_bytes()
    assert instalado.stat().st_mode & 0o777 == 0o755
    assert s.checklist("ConRefresco").returncode == 0

    nuevo = instalado.read_bytes()
    instalado.write_text("#!/bin/bash\necho a mano\n")
    r = s.checklist("ConRefresco")
    assert r.returncode == 1
    assert "refresh_estimacion.sh distinto" in r.stdout
    instalado.write_bytes(nuevo)

    assert s.rollback("ConRefresco").returncode == 1
    assert s.estado_diario() == "revertido"
    assert instalado.read_text() == "#!/bin/bash\necho viejo\n"
    assert not (s.srv / "tools/refresh_estimacion.sh").exists()


def test_arreglos01_a_las_migraciones_del_plan_entran_en_el_despliegue(tmp_path):
    """ARREGLOS 01 A: migraciones_de incluye las migraciones *_arreglos01_* con cabecera y
    reversa, para que el despliegue las aplique en vez de saltarlas."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    (migrations / "0083_arreglos01_prueba.sql").write_text(
        "-- sonda-aplicada: SELECT to_regclass('public.arreglos01_prueba') IS NOT NULL\n"
        "SELECT 1;\n",
        encoding="utf-8",
        newline="\n",
    )
    (migrations / "0083_reversa_arreglos01_prueba.sql").write_text(
        "SELECT 1;\n", encoding="utf-8", newline="\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos01 a")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0083_arreglos01_prueba.sql\tSELECT to_regclass" in r.stdout


def test_arreglos02_a_las_migraciones_del_plan_entran_en_el_despliegue(tmp_path):
    """ARREGLOS 02 A: migraciones_de incluye las migraciones *_arreglos02_* con cabecera y
    reversa, para que el despliegue las aplique en vez de saltarlas."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    (migrations / "0086_arreglos02_prueba.sql").write_text(
        "-- sonda-aplicada: SELECT to_regclass('public.arreglos02_prueba') IS NOT NULL\n"
        "SELECT 1;\n",
        encoding="utf-8",
        newline="\n",
    )
    (migrations / "0086_reversa_arreglos02_prueba.sql").write_text(
        "SELECT 1;\n", encoding="utf-8", newline="\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos02 a")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0086_arreglos02_prueba.sql\tSELECT to_regclass" in r.stdout


def test_arreglos05_a_la_migracion_del_bloque_entra_en_el_despliegue(tmp_path):
    """ARREGLOS 05 A: migraciones_de incluye la 0094 real del bloque, con su cabecera de sonda
    y su reversa, para que el despliegue la aplique en vez de saltarla."""
    ida = ROOT / "migrations" / "0094_arreglos05_ciclo_origen.sql"
    reversa = ROOT / "migrations" / "0094_reversa_arreglos05_ciclo_origen.sql"
    assert ida.exists() and reversa.exists(), "falta la migracion 0094 o su reversa"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    shutil.copy(ida, migrations / ida.name)
    shutil.copy(reversa, migrations / reversa.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 a")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0094_arreglos05_ciclo_origen.sql\tSELECT CASE WHEN NOT EXISTS" in r.stdout


def test_arreglos05_b_la_migracion_del_bloque_entra_en_el_despliegue(tmp_path):
    """ARREGLOS 05 B: migraciones_de incluye la 0095 real del bloque, con su cabecera de sonda
    y su reversa, y rechaza la ida sin esa reversa al lado."""
    ida = ROOT / "migrations" / "0095_arreglos05_evidencia_previa.sql"
    reversa = ROOT / "migrations" / "0095_reversa_arreglos05_evidencia_previa.sql"
    assert ida.exists() and reversa.exists(), "falta la migracion 0095 o su reversa"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    shutil.copy(ida, migrations / ida.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 b sin reversa")

    sin_reversa = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )
    assert sin_reversa.returncode != 0, "sin reversa el instalador no debe listar la ida"
    assert "reversa" in sin_reversa.stderr

    shutil.copy(reversa, migrations / reversa.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 b")
    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0095_arreglos05_evidencia_previa.sql\tSELECT CASE WHEN NOT EXISTS" in r.stdout
    assert "0095_reversa_arreglos05_evidencia_previa.sql" not in r.stdout


def test_arreglos05_c_la_migracion_del_bloque_entra_en_el_despliegue(tmp_path):
    """ARREGLOS 05 C: migraciones_de incluye la 0097 real del bloque, con su cabecera de sonda
    y su reversa, y rechaza la ida sin esa reversa al lado."""
    ida = ROOT / "migrations" / "0097_arreglos05_reposicion.sql"
    reversa = ROOT / "migrations" / "0097_reversa_arreglos05_reposicion.sql"
    assert ida.exists() and reversa.exists(), "falta la migracion 0097 o su reversa"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    shutil.copy(ida, migrations / ida.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 c sin reversa")

    sin_reversa = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )
    assert sin_reversa.returncode != 0, "sin reversa el instalador no debe listar la ida"
    assert "reversa" in sin_reversa.stderr

    shutil.copy(reversa, migrations / reversa.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 c")
    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0097_arreglos05_reposicion.sql	SELECT" in r.stdout
    assert "0097_reversa_arreglos05_reposicion.sql" not in r.stdout


def test_arreglos05_e_la_migracion_del_bloque_entra_en_el_despliegue(tmp_path):
    """ARREGLOS 05 E: migraciones_de incluye la 0098 real del bloque, con su
    cabecera de sonda y su reversa, y rechaza la ida sin esa reversa al lado."""
    ida = ROOT / "migrations" / "0098_arreglos05_indice_shadow.sql"
    reversa = ROOT / "migrations" / "0098_reversa_arreglos05_indice_shadow.sql"
    assert ida.exists() and reversa.exists(), "falta la migracion 0098 o su reversa"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    shutil.copy(ida, migrations / ida.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 e sin reversa")

    sin_reversa = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )
    assert sin_reversa.returncode != 0, "sin reversa el instalador no debe listar la ida"
    assert "reversa" in sin_reversa.stderr

    shutil.copy(reversa, migrations / reversa.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos05 e")
    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0098_arreglos05_indice_shadow.sql	SELECT" in r.stdout
    assert "0098_reversa_arreglos05_indice_shadow.sql" not in r.stdout


def test_arreglos03_base_las_migraciones_del_plan_entran_en_el_despliegue(tmp_path):
    """ARREGLOS 03 BASE: migraciones_de incluye las migraciones *_arreglos03_* con
    cabecera y reversa sin perder las etiquetas ajenas (arreglos01, arreglos02),
    para que el despliegue aplique las cinco del plan en vez de saltarlas."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    for numero, etiqueta in ((87, "arreglos01"), (88, "arreglos02"), (89, "arreglos03")):
        (migrations / f"00{numero}_{etiqueta}_prueba.sql").write_text(
            f"-- sonda-aplicada: SELECT to_regclass('public.{etiqueta}_prueba') IS NOT NULL\n"
            "SELECT 1;\n",
            encoding="utf-8",
            newline="\n",
        )
        (migrations / f"00{numero}_reversa_{etiqueta}_prueba.sql").write_text(
            "SELECT 1;\n", encoding="utf-8", newline="\n"
        )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arreglos03 base")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0087_arreglos01_prueba.sql\tSELECT to_regclass" in r.stdout
    assert "0088_arreglos02_prueba.sql\tSELECT to_regclass" in r.stdout
    assert "0089_arreglos03_prueba.sql\tSELECT to_regclass" in r.stdout


def test_temporada01_i_migracion_en_migraciones_de(tmp_path):
    """TEMPORADA 01 I.1: migraciones_de incluye las migraciones *_temporada01_*
    con cabecera y reversa, sin perder las etiquetas que ya estaban (arreglos02,
    arreglos03): sin esto el despliegue no aplica la migracion del bloque I."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    for numero, etiqueta in ((88, "arreglos02"), (89, "arreglos03"), (92, "temporada01")):
        (migrations / f"00{numero}_{etiqueta}_prueba.sql").write_text(
            f"-- sonda-aplicada: SELECT to_regclass('public.{etiqueta}_prueba') IS NOT NULL\n"
            "SELECT 1;\n",
            encoding="utf-8",
            newline="\n",
        )
        (migrations / f"00{numero}_reversa_{etiqueta}_prueba.sql").write_text(
            "SELECT 1;\n", encoding="utf-8", newline="\n"
        )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "temporada01 i")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )

    assert r.returncode == 0, r.stderr
    assert "0088_arreglos02_prueba.sql\tSELECT to_regclass" in r.stdout
    assert "0089_arreglos03_prueba.sql\tSELECT to_regclass" in r.stdout
    assert "0092_temporada01_prueba.sql\tSELECT to_regclass" in r.stdout


def test_estimacion_s4_migracion_en_migraciones_de():
    """C2 / S4: migraciones_de lista 0093_estimacion_s4_caja_real_mx.sql y resuelve su reversa."""
    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )
    assert r.returncode == 0, r.stderr
    assert "0093_estimacion_s4_caja_real_mx.sql\tSELECT " in r.stdout
    assert (ROOT / "migrations" / "0093_reversa_estimacion_s4_caja_real_mx.sql").exists()


def test_migraciones_de_umbral_numerico_incluye_futuras_y_excluye_viejas(tmp_path):
    """Ola G2: migraciones_de selecciona por umbral numerico >= 0076 (no por
    lista de nombres de plan), excluyendo < 0076 y *_reversa_*."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tools/despliegue").mkdir(parents=True)
    shutil.copy(ROOT / "tools/despliegue/comun.sh", repo / "tools/despliegue/comun.sh")
    migrations = repo / "migrations"
    migrations.mkdir()
    (migrations / "0075_vieja_sin_sonda.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (migrations / "0094_futuro_plan_nuevo.sql").write_text(
        "-- sonda-aplicada: SELECT true\nSELECT 1;\n", encoding="utf-8", newline="\n"
    )
    (migrations / "0094_reversa_futuro_plan_nuevo.sql").write_text(
        "SELECT 1;\n", encoding="utf-8", newline="\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "umbral")

    r = subprocess.run(
        ["bash", "-c", ". tools/despliegue/comun.sh && migraciones_de HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "ORBIT_SIMULACION": "0"},
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0094_futuro_plan_nuevo.sql\tSELECT true"


def _compose_log(s: Servidor) -> list[str]:
    return [ln for ln in (s.ctl / "docker.log").read_text().splitlines() if " compose " in ln]


def test_arreglos01_m_con_app_cli_vivo_el_despliegue_no_recrea_y_sale_75(s):
    """ARREGLOS 01 M.1: un trabajo que arranca durante el build no se corta; el paso 5 sale 75
    sin recrear y la reversa (que no puede quedar bloqueada) recrea con AVISO."""
    inicial = _inicial(s)
    (s.ctl / "cli_vivo").touch()
    r = s.desplegar("Fm", AUTO03_ESPERA_S="1", AUTO03_ESPERA_REVERSA_S="1")
    assert r.returncode == 75, r.stdout + r.stderr
    lineas = _compose_log(s)
    builds = [i for i, ln in enumerate(lineas) if ln.endswith(" build app")]
    ups = [i for i, ln in enumerate(lineas) if " up " in ln]
    assert builds and ups, lineas
    # El unico up es el de la reversa: el paso 5 no recreo con el app.cli vivo.
    assert ups[0] > builds[-1], lineas
    assert "AVISO: procesos app.cli vivos" in r.stderr
    assert _inicial(s) == inicial
    assert s.estado_diario() == "revertido"


def test_arreglos01_m_sin_procesos_el_despliegue_recrea_y_sale_0(s):
    """ARREGLOS 01 M.1: sin procesos app.cli el paso 5 recrea la imagen ya construida."""
    r = s.desplegar("Fm")
    assert r.returncode == 0, r.stdout + r.stderr
    lineas = _compose_log(s)
    build = next(i for i, ln in enumerate(lineas) if ln.endswith(" build app"))
    up = next(i for i, ln in enumerate(lineas) if ln.endswith(" up -d --no-deps --no-build app"))
    assert build < up, lineas
    assert s.sha_srv() == s.rev("Fm")
    assert s.estado() == (s.rev("Fm"), "Fm", LIVE)


def test_arreglos01_m_docker_top_con_contenedor_parado_recrea_y_sale_0(s):
    """F4: "is not running" es contenedor parado, no un proceso vivo; recrea y sale 0."""
    (s.ctl / "top_parado").touch()
    r = s.desplegar("Fm")
    assert r.returncode == 0, r.stdout + r.stderr
    lineas = _compose_log(s)
    build = next(i for i, ln in enumerate(lineas) if ln.endswith(" build app"))
    up = next(i for i, ln in enumerate(lineas) if ln.endswith(" up -d --no-deps --no-build app"))
    assert build < up, lineas
    assert s.estado() == (s.rev("Fm"), "Fm", LIVE)


def test_arreglos01_m_docker_top_con_error_desconocido_aborta_sin_recrear(s):
    """F4: un fallo de docker top distinto de parado/ausente aborta antes del up."""
    (s.ctl / "top_error").touch()
    r = s.desplegar("Fm")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "ABORTA: docker top orbit-app-1" in r.stderr
    lineas = _compose_log(s)
    assert any(ln.endswith(" build app") for ln in lineas), lineas
    assert not any(" up " in ln for ln in lineas), lineas


def test_arreglos01_m_guarda_ocupada_con_diario_ilegible_sale_1_sin_estado_terminal(s):
    """F4: si falla la lectura del diario al salir 75, sale 1 y no anota estado terminal."""
    (s.ctl / "top").write_text("UID PID CMD\n10001 9 python -m app.cli ingest\n")
    (s.ctl / "ssh_falla_ultimo").touch()
    r = s.desplegar("Fm", AUTO03_ESPERA_S="1", AUTO03_ESPERA_REVERSA_S="1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "ABORTA: no pude leer" in r.stderr
    estados = [ln for ln in s.ultimo() if ln.startswith("ESTADO=")]
    assert estados[-1] == "ESTADO=guardas", estados
    assert not any(
        e in ("ESTADO=abortado_sin_cambios", "ESTADO=guardas_con_cambios") for e in estados
    ), estados


def test_arreglos01_m_la_espera_no_pasa_del_tope_del_motor(s):
    """F1: la espera de app.cli se acota al presupuesto que queda del tope del motor."""
    inicial = _inicial(s)
    (s.ctl / "cli_vivo").touch()
    t0 = time.monotonic()
    r = s.desplegar(
        "Fm",
        AUTO03_ESPERA_S="600",
        AUTO03_ESPERA_REVERSA_S="1",
        AUTO03_TOPE_MOTOR_S="3",
    )
    assert r.returncode == 75, r.stdout + r.stderr
    assert time.monotonic() - t0 < 60
    lineas = _compose_log(s)
    builds = [i for i, ln in enumerate(lineas) if ln.endswith(" build app")]
    ups = [i for i, ln in enumerate(lineas) if " up " in ln]
    assert builds and ups, lineas
    assert ups[0] > builds[-1], lineas
    assert "AVISO: procesos app.cli vivos" in r.stderr
    assert _inicial(s) == inicial
    assert s.estado_diario() == "revertido"


def _instalador_cron_orbit(tmp_path: Path, actual: str, bloque: str):
    bin_ = tmp_path / "bin"
    bin_.mkdir(parents=True, exist_ok=True)
    (bin_ / "crontab").write_text(CRONTAB, encoding="utf-8", newline="\n")
    (bin_ / "crontab").chmod(0o755)
    avisa = bin_ / "cron-avisa"
    avisa.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    avisa.chmod(0o755)
    ruta_bloque = tmp_path / "crontab-orbit.txt"
    ruta_bloque.write_text(bloque, encoding="utf-8", newline="\n")
    crontab = tmp_path / "crontab"
    crontab.write_text(actual, encoding="utf-8", newline="\n")
    entorno = {
        **os.environ,
        "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}",
        "ORBIT_FAKE_CRONTAB": str(crontab),
        "ORBIT_CRON_ARCHIVO": str(tmp_path / "archive"),
        "ORBIT_CRON_AVISA": str(avisa),
        "ORBIT_CRON_BLOQUE": str(ruta_bloque),
    }
    return entorno, crontab


def _corre_cron_orbit(
    entorno: dict[str, str], accion: str, *args: str
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(ROOT / "tools/despliegue/cron_orbit.sh"), accion, *args],
        env=entorno,
        text=True,
        capture_output=True,
        check=False,
    )


BLOQUE_N = (
    "# === Orbit (prueba N) ===\n"
    "# job_key=avisos-campana\n"
    '5 8 * * * /usr/local/bin/cron-avisa --nombre "Avisos" --cada 24 -- /bin/bash -c '
    "'docker exec orbit-app-1 python -m app.cli avisos-campana'"
    " >> /mnt/data/appdata/orbit/logs/avisos-campana.log 2>&1\n"
    "# job_key=ads_optimizer:amazon_us\n"
    '40 8 * * * /usr/local/bin/cron-avisa --nombre "Optimizador" --cada 24 -- /bin/bash -c '
    "'docker exec orbit-app-1 python -m app.cli cycle --platform amazon_us'"
    " >> /mnt/data/appdata/orbit/logs/optimizer.log 2>&1\n"
)

CRONTAB_N_MUCHOS = (
    "# === Orbit (viejo) ===\n"
    "# job_key=avisos-campana\n"
    '5 8 * * * /usr/local/bin/cron-avisa --nombre "A" --cada 24 -- /bin/sh -c "echo a"\n'
    "# job_key=x\n"
    '6 8 * * * /usr/local/bin/cron-avisa --nombre "B" --cada 24 -- /bin/sh -c "echo b"\n'
    "# job_key=y\n"
    '7 8 * * * /usr/local/bin/cron-avisa --nombre "C" --cada 24 -- /bin/sh -c "echo c"\n'
    "# === Accounting ===\n"
    "0 0 * * * /usr/bin/accounting >> /var/log/accounting.log 2>&1\n"
    '0 8 * * * /usr/local/bin/cron-avisa --nombre "Fuera" --cada 24 -- /bin/sh -c "echo fuera"\n'
)

CRONTAB_N = (
    "# === Orbit (viejo) ===\n"
    "# job_key=avisos-campana\n"
    "5 8 * * * docker exec orbit-app-1 python -m app.cli avisos-campana"
    " >> /mnt/data/appdata/orbit/logs/avisos-campana.log 2>&1\n"
    "# job_key=ads_optimizer:amazon_us\n"
    "40 8 * * * docker exec orbit-app-1 python -m app.cli cycle --platform amazon_us"
    " >> /mnt/data/appdata/orbit/logs/optimizer.log 2>&1\n"
    "# job_key=ads-salud\n"
    "*/10 10-12 * * * docker exec orbit-app-1 python -m app.cli ads-salud"
    " >> /mnt/data/appdata/orbit/logs/ads-salud.log 2>&1\n"
    "# === Accounting ===\n"
    "0 0 * * * /usr/bin/accounting >> /var/log/accounting.log 2>&1\n"
    '0 8 * * * /usr/local/bin/cron-avisa --nombre "Fuera" --cada 24 -- /bin/sh -c "echo fuera"\n'
)


def test_arreglos01_n_el_instalador_no_quita_cron_avisa(tmp_path):
    """N.2: instalar el bloque canonico conserva las envolturas cron-avisa, no toca lo
    de fuera y es idempotente; si el bloque dejaria menos avisos, aborta sin escribir."""
    entorno, crontab = _instalador_cron_orbit(tmp_path / "ok", CRONTAB_N, BLOQUE_N)
    r = _corre_cron_orbit(entorno, "instala")
    assert r.returncode == 0, r.stderr
    texto = crontab.read_text(encoding="utf-8")
    assert texto.count(BLOQUE_N.rstrip("\n")) == 1
    assert "5 8 * * * docker exec orbit-app-1 python -m app.cli avisos-campana" not in texto
    assert "*/10 10-12 * * * docker exec" not in texto
    assert "# === Accounting ===\n0 0 * * * /usr/bin/accounting" in texto
    assert 'cron-avisa --nombre "Fuera"' in texto
    assert texto.count("cron-avisa") == 3, "dos del bloque y la de fuera"

    assert _corre_cron_orbit(entorno, "revisa").returncode == 0
    r = _corre_cron_orbit(entorno, "instala")
    assert r.returncode == 0, r.stderr
    assert "sin cambios" in r.stdout
    assert crontab.read_text(encoding="utf-8") == texto

    # prepara deja respaldo y NO escribe; instala usa ese respaldo.
    entorno_p, crontab_p = _instalador_cron_orbit(tmp_path / "prepara", CRONTAB_N, BLOQUE_N)
    r = _corre_cron_orbit(entorno_p, "prepara")
    assert r.returncode == 0, r.stderr
    respaldo_p = next(
        ln.split("=", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("respaldo=")
    )
    assert crontab_p.read_text(encoding="utf-8") == CRONTAB_N, "prepara no debe escribir"
    assert Path(respaldo_p).read_text(encoding="utf-8") == CRONTAB_N
    r = _corre_cron_orbit(entorno_p, "instala", respaldo_p)
    assert r.returncode == 0, r.stderr
    assert "bloque Orbit instalado" in r.stdout
    assert BLOQUE_N.rstrip("\n") in crontab_p.read_text(encoding="utf-8")

    # Si el crontab cambia entre prepara e instala, aborta en vez de pisarlo.
    entorno_r, crontab_r = _instalador_cron_orbit(tmp_path / "carrera", CRONTAB_N, BLOQUE_N)
    r = _corre_cron_orbit(entorno_r, "prepara")
    respaldo_r = next(
        ln.split("=", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("respaldo=")
    )
    crontab_r.write_text(CRONTAB_N + "# cambio a mano\n", encoding="utf-8", newline="\n")
    r = _corre_cron_orbit(entorno_r, "instala", respaldo_r)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "cambio entre prepara" in r.stderr

    # Un bloque canonico con menos avisos que el del host aborta sin escribir.
    bloque_corto = BLOQUE_N.split("# job_key=ads_optimizer")[0]
    entorno2, crontab2 = _instalador_cron_orbit(tmp_path / "corto", CRONTAB_N_MUCHOS, bloque_corto)
    antes = crontab2.read_text(encoding="utf-8")
    r = _corre_cron_orbit(entorno2, "instala")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "menos avisos" in r.stderr
    assert crontab2.read_text(encoding="utf-8") == antes

    # Dos bloques Orbit: aborta sin escribir.
    doble = CRONTAB_N + "# === Orbit (duplicado) ===\n0 1 * * * echo otro\n"
    entorno3, crontab3 = _instalador_cron_orbit(tmp_path / "doble", doble, BLOQUE_N)
    antes3 = crontab3.read_text(encoding="utf-8")
    r = _corre_cron_orbit(entorno3, "instala")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "2 bloques" in r.stderr
    assert crontab3.read_text(encoding="utf-8") == antes3

    # Sin cron-avisa en el host, revisa tambien falla: el bloque no podria correr.
    entorno4, _ = _instalador_cron_orbit(tmp_path / "sin-avisa", CRONTAB_N, BLOQUE_N)
    entorno4["ORBIT_CRON_AVISA"] = str(tmp_path / "sin-avisa" / "no-existe")
    r = _corre_cron_orbit(entorno4, "revisa")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "falta" in r.stderr


def test_arreglos01_n_el_despliegue_instala_el_bloque_orbit(s):
    """N.3: el despliegue corre revisa en el ensayo e instala el bloque canonico al
    desplegar; el resto del crontab (reputacion) queda igual y no se pierden avisos."""
    crontab = s.ctl / "crontab"
    crontab.write_text(CRONTAB_GON, encoding="utf-8", newline="\n")
    avisa = s.ctl / "cron-avisa"
    avisa.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    avisa.chmod(0o755)
    r = s.desplegar("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa))
    assert r.returncode == 0, r.stdout + r.stderr
    texto = crontab.read_text(encoding="utf-8")
    canon = (ROOT / "tools/despliegue/crontab-orbit.txt").read_text(encoding="utf-8")
    assert texto.count("# === Orbit (") == 1
    assert canon.rstrip("\n") in texto
    assert "reputacion alertas" in texto
    assert 'MAILTO=""' in texto
    assert texto.count("cron-avisa") == canon.count("cron-avisa")

    entorno = s.entorno(
        ORBIT_CRON_BLOQUE=str(ROOT / "tools/despliegue/crontab-orbit.txt"),
        ORBIT_CRON_AVISA=str(avisa),
    )
    assert _corre_cron_orbit(entorno, "revisa").returncode == 0
    # P0-11: checklist.sh exige cron_orbit revisa en verde y falla ROJO si hay deriva.
    assert s.checklist("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa)).returncode == 0
    crontab.write_text(CRONTAB_GON, encoding="utf-8", newline="\n")
    r_chk = s.checklist("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa))
    assert r_chk.returncode == 1
    assert "FALLA cron de Orbit" in r_chk.stdout
    crontab.write_text(texto, encoding="utf-8", newline="\n")

    diario = s.ultimo()
    assert "CRON=orbit" in diario
    respaldo = [ln for ln in diario if ln.startswith("CRON_ARCHIVO=")]
    assert len(respaldo) == 1, diario
    eventos = (s.ctl / "eventos.log").read_text(encoding="utf-8").splitlines()
    assert eventos == ["DIARIO:CRON_ARCHIVO", "DIARIO:CRON=orbit", "ESCRITURA"], eventos
    r = s.rollback("ConCronOrbit")
    assert r.returncode == 1, r.stdout + r.stderr
    assert s.estado_diario() == "revertido"
    assert crontab.read_text(encoding="utf-8") == CRONTAB_GON


def test_checklist_cron_orbit_usa_sha_desplegado_en_monotonia(s):
    """Si produccion ya corre un descendiente con nuevo horario, verificar el ancestro
    acepta el bloque del descendiente desplegado y rechaza el bloque viejo."""
    crontab = s.ctl / "crontab"
    crontab.write_text(CRONTAB_GON, encoding="utf-8", newline="\n")
    avisa = s.ctl / "cron-avisa"
    avisa.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    avisa.chmod(0o755)
    assert s.desplegar("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa)).returncode == 0
    assert s.checklist("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa)).returncode == 0
    texto_viejo = crontab.read_text(encoding="utf-8")
    assert s.desplegar("ConCronOrbit2", ORBIT_CRON_AVISA=str(avisa)).returncode == 0
    assert s.checklist("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa)).returncode == 0
    crontab.write_text(texto_viejo, encoding="utf-8", newline="\n")
    r_viejo = s.checklist("ConCronOrbit", ORBIT_CRON_AVISA=str(avisa))
    assert r_viejo.returncode == 1
    assert "FALLA cron de Orbit" in r_viejo.stdout


def test_cron_orbit_deduplica_jev_vigia_fuera_del_bloque_y_restaura(s):
    """Ola G2: si jev-vigia estaba fuera del bloque Orbit, cron_orbit.sh falla
    revisa, lo elimina de fuera al instalar (dejando una sola entrada dentro del
    bloque) y restaura devuelve su posicion previa sin tocar tareas ajenas."""
    crontab = s.ctl / "crontab"
    reputacion = "0 9 * * * docker exec orbit-app-1 python -m app.cli reputacion alertas\n"
    previo = CRONTAB_GON.replace(reputacion, reputacion + LINEAS_VIGIA, 1)
    crontab.write_text(previo, encoding="utf-8", newline="\n")
    avisa = s.ctl / "cron-avisa"
    avisa.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    avisa.chmod(0o755)
    entorno = s.entorno(
        ORBIT_CRON_BLOQUE=str(ROOT / "tools/despliegue/crontab-orbit.txt"),
        ORBIT_CRON_AVISA=str(avisa),
        ORBIT_CRON_ARCHIVO=str(s.srv / "archive"),
    )
    assert _corre_cron_orbit(entorno, "revisa").returncode == 1
    r = _corre_cron_orbit(entorno, "instala")
    assert r.returncode == 0, r.stdout + r.stderr
    instalado = crontab.read_text(encoding="utf-8")
    assert instalado.count("app.cli jev-vigia") == 1
    assert "reputacion alertas" in instalado
    assert _corre_cron_orbit(entorno, "revisa").returncode == 0
    respaldo = next(
        ln.split("=", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("respaldo=")
    )
    r_rest = _corre_cron_orbit({**entorno, "ORBIT_CRON_RESPALDO": respaldo}, "restaura")
    assert r_rest.returncode == 0, r_rest.stdout + r_rest.stderr
    assert crontab.read_text(encoding="utf-8") == previo

    # Caso duplicado: bloque canonico ya presente + copia externa (fuera del bloque) con cron-avisa.
    # prepara e instala deben limpiar la copia externa sin que la guarda de avisos aborte.
    duplicado = instalado.replace(reputacion, reputacion + LINEAS_VIGIA, 1)
    crontab.write_text(duplicado, encoding="utf-8", newline="\n")
    assert _corre_cron_orbit(entorno, "revisa").returncode == 1
    r_prep = _corre_cron_orbit(entorno, "prepara")
    assert r_prep.returncode == 0, r_prep.stdout + r_prep.stderr
    respaldo_dup = next(
        ln.split("=", 1)[1] for ln in r_prep.stdout.splitlines() if ln.startswith("respaldo=")
    )
    r_inst = _corre_cron_orbit({**entorno, "ORBIT_CRON_RESPALDO_NUEVO": respaldo_dup}, "instala")
    assert r_inst.returncode == 0, r_inst.stdout + r_inst.stderr
    assert crontab.read_text(encoding="utf-8").count("app.cli jev-vigia") == 1
    assert _corre_cron_orbit(entorno, "revisa").returncode == 0


# ---------------------------------------------------------------------------
# DESPLIEGUE 01: la guarda no espera a un harvest en pending_veto
# ---------------------------------------------------------------------------

_ESTADOS_HARVEST = (
    ("pending_veto", 0),
    ("released", 1),
    ("applying", 1),
    ("applied", 0),
    ("failed", 0),
    ("vetoed", 0),
    ("discarded", 0),
)

_TRANSICIONES_HARVEST = {
    "pending_veto": (),
    "released": ("released",),
    "applying": ("released", "applying"),
    "applied": ("released", "applying", "applied"),
    "failed": ("released", "applying", "failed"),
    "vetoed": ("vetoed",),
    "discarded": ("discarded",),
}

_SELLO_ESTADO = {
    "released": "released_at",
    "applying": "applying_at",
    "applied": "applied_at",
    "failed": "failed_at",
    "vetoed": "vetoed_at",
    "discarded": "discarded_at",
}


def _consulta_de_estado_guardas() -> str:
    """El SQL real de estado_guardas, extraido del heredoc de comun.sh."""
    texto = (ROOT / "tools/despliegue/comun.sh").read_text(encoding="utf-8")
    inicio = texto.index("estado_guardas() {")
    inicio = texto.index("<<'SQL'\n", inicio) + len("<<'SQL'\n")
    fin = texto.index("\nSQL\n", inicio)
    return texto[inicio:fin] + "\n"


def _campo_harvest_en_cola(conn) -> int:
    # El heredoc devuelve 4 campos; app_cli lo agrega el shell con docker top.
    fila = conn.execute(_consulta_de_estado_guardas()).fetchone()[0]
    campos = fila.split("|")
    assert len(campos) == 4, fila
    return int(campos[2])


def _siembra_harvest(conn, estado: str, termino: str) -> int:
    """Crea una fila harvest de apply_queue en `estado` con sus claves foraneas."""
    config_id = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('despliegue01', '{}'::jsonb)"
        " RETURNING id"
    ).fetchone()[0]
    ciclo = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
    ).fetchone()[0]
    campana = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id)"
        " VALUES ('amazon_us', 'campaign', %s) RETURNING id",
        (f"d01-{estado}-camp",),
    ).fetchone()[0]
    grupo = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
        " VALUES ('amazon_us', 'ad_group', %s, %s) RETURNING id",
        (f"d01-{estado}-grupo", campana),
    ).fetchone()[0]
    decision_id = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, config_version_id,"
        " data_observed_at, window_start, window_end, search_term, new_value, value_currency,"
        " inputs) VALUES (%s, %s, 'harvest', %s, now() - interval '40 days',"
        " CURRENT_DATE - 60, CURRENT_DATE - 30, %s, 0.75, 'USD', '{}'::jsonb) RETURNING id",
        (ciclo, grupo, config_id, termino),
    ).fetchone()[0]
    cola = conn.execute(
        "INSERT INTO apply_queue (platform, ad_entity_id, kind, search_term, decision_id,"
        " modo, estado, vence_el, request_payload)"
        " VALUES ('amazon_us', %s, 'harvest', %s, %s, 'live', 'pending_veto',"
        " now() + interval '48 hours', '{}'::jsonb) RETURNING id",
        (grupo, termino, decision_id),
    ).fetchone()[0]
    for paso in _TRANSICIONES_HARVEST[estado]:
        conn.execute(
            f"UPDATE apply_queue SET estado = %s, {_SELLO_ESTADO[paso]} = now() WHERE id = %s",
            (paso, cola),
        )
    return cola


@pytest.mark.parametrize(("estado", "esperado"), _ESTADOS_HARVEST)
def test_guarda_de_despliegue_no_espera_un_harvest_en_pending_veto(db_template, estado, esperado):
    """DESPLIEGUE 01: el tercer campo de estado_guardas cuenta solo released y
    applying. pending_veto espera su ventana de veto y no bloquea el despliegue;
    los terminales tampoco. Las demas guardas no cambian."""
    conn, _dsn = db_template
    _siembra_harvest(conn, estado, f"termino {estado}")
    assert _campo_harvest_en_cola(conn) == esperado
