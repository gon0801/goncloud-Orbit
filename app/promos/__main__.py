"""Entrada de la ingesta de promociones: `python -m app.promos ingest --platform ...`.

`app/cli.py` esta en su tope, asi que este subsistema trae su propio punto de
entrada, igual que el cron de `python -m app.meli.catalogo`. Solo lectura contra
la plataforma pedida (Mercado Libre o Amazon MX/US); `ORBIT_DSN_INGEST` es
obligatorio (fail-closed) y el resultado se sella en `ingest_run` como cualquier
otra ingesta.

Uso:
    python -m app.promos ingest --platform meli
    python -m app.promos ingest --platform amazon_mx
    python -m app.promos ingest --platform amazon_us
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


def main(argv: list[str] | None = None) -> int:
    """0 corrida ok, 1 corrida fallida, 2 sin DSN o argumentos invalidos."""
    parser = argparse.ArgumentParser(
        prog="python -m app.promos",
        description="Ingesta de solo lectura de promociones (PROMOCIONES 01).",
    )
    sub = parser.add_subparsers(dest="comando", required=True)
    ingesta = sub.add_parser("ingest", help="lee las promociones de una plataforma")
    ingesta.add_argument("--platform", required=True, choices=PLATAFORMAS)
    args = parser.parse_args(argv)

    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir promociones (fail-closed)",
            file=sys.stderr,
        )
        return 2
    redact_dsn(dsn)
    if args.comando != "ingest":  # pragma: no cover - argparse ya lo exige
        parser.print_usage(sys.stderr)
        return 2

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


if __name__ == "__main__":
    sys.exit(main())
