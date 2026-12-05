"""Entrada de promociones: `python -m app.promos <comando>`.

`app/cli.py` esta en su tope, asi que este subsistema trae su propio punto de
entrada, igual que el cron de `python -m app.meli.catalogo`.

Comandos:
    python -m app.promos ingest --platform meli
    python -m app.promos ingest --platform amazon_mx
    python -m app.promos ingest --platform amazon_us
    python -m app.promos modo --platform meli --modo off|live --actor <nombre>

`ingest` es solo lectura contra la plataforma y sella en `ingest_run` con
`ORBIT_DSN_INGEST` (fail-closed). `modo` escribe el permiso de escritura por
`config_write.guarda_config` con `ORBIT_DSN_ADMIN`; nunca SQL a mano. La
ausencia de la clave es `off` por diseno.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from app.db import connect
from app.promos.amazon import ingesta_promos as ingesta_amazon
from app.promos.meli import ingesta_promos as ingesta_meli
from app.redaction import install_scrub_filter, redact_dsn, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

PLATAFORMAS = ("meli", "amazon_mx", "amazon_us")


def _ingest(args: argparse.Namespace) -> int:
    """0 corrida ok, 1 corrida fallida, 2 sin DSN o argumentos invalidos."""
    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir promociones (fail-closed)",
            file=sys.stderr,
        )
        return 2
    redact_dsn(dsn)
    conn = None
    try:
        conn = connect(dsn)
        if args.platform == "meli":
            resultado = ingesta_meli(conn, args.platform)
        else:
            resultado = ingesta_amazon(conn, args.platform)
    except Exception as exc:
        print(f"ingesta de promociones fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()

    print(
        f"promos_{args.platform}: run={resultado.run_id} ok={resultado.ok}"
        f" escritos={resultado.escritos} omitidos={resultado.omitidos}"
        f" llamadas={resultado.llamadas}"
    )
    if not resultado.ok:
        print(f"ingesta de promociones incompleta: {resultado.skip_reason}", file=sys.stderr)
        return 1
    return 0


def _modo(args: argparse.Namespace) -> int:
    """0 modo aplicado (o ya vigente), 1 fallo, 2 uso o DSN invalido."""
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print(
            "ORBIT_DSN_ADMIN no esta definido: no se puede cambiar el modo (fail-closed)",
            file=sys.stderr,
        )
        return 2
    redact_dsn(dsn)
    from app.promos.acciones import AccionDesconocida, cambia_modo_promos

    conn = None
    try:
        conn = connect(dsn)
        resultado = cambia_modo_promos(
            conn,
            plataforma=args.platform,
            modo=args.modo,
            actor=args.actor,
        )
    except (AccionDesconocida, ValueError) as exc:
        print(f"modo de promociones invalido (exit 2): {scrub(str(exc))}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"cambio de modo de promociones fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()
    if not resultado["cambio"]:
        print(
            f"la escritura de promociones de {resultado['plataforma']} ya era {resultado['modo']}"
        )
        return 0
    print(
        f"escritura de promociones de {resultado['plataforma']}: {resultado['modo']}"
        f" (config_version={resultado['config_version_id']})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.promos",
        description="Ingesta de promociones y su permiso de escritura (PROMOCIONES 01).",
    )
    sub = parser.add_subparsers(dest="comando", required=True)
    ingesta = sub.add_parser("ingest", help="lee las promociones de una plataforma")
    ingesta.add_argument("--platform", required=True, choices=PLATAFORMAS)
    modo = sub.add_parser("modo", help="cambia el permiso de escritura de promociones")
    modo.add_argument("--platform", required=True, choices=PLATAFORMAS)
    modo.add_argument("--modo", required=True, choices=("off", "live"))
    modo.add_argument("--actor", required=True, help="quien firma el cambio")
    args = parser.parse_args(argv)

    if args.comando == "ingest":
        return _ingest(args)
    if args.comando == "modo":  # pragma: no cover - argparse ya lo exige
        return _modo(args)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
