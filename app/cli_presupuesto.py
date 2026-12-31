"""Comandos `presupuesto-*` de AUTO-05; la orquestacion vive en `app.cycle_presupuesto`."""

from __future__ import annotations

import datetime as dt
import os
import socket
import sys
from collections.abc import Callable
from functools import partial

from app import config_write, metricas_listas, presupuesto_io
from app import cycle as ciclo
from app.db import connect
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.redaction import scrub


def registra(sub) -> None:
    """Registra `presupuesto-modo`, `presupuesto-ciclo` y `presupuesto-recupera` en `app.cli`."""
    plats = sorted(PLATAFORMAS_MONEDA)
    p_modo = sub.add_parser(
        "presupuesto-modo",
        help="lee o cambia atomicamente ads_presupuesto_<plataforma> y ads_presupuesto_grupo_<id>",
        allow_abbrev=False,
    )
    p_modo.add_argument("--platform", required=True, choices=plats)
    p_modo.add_argument("--grupo-id", required=True, type=int)
    p_modo.add_argument("--modo", choices=("off", "shadow", "live"), default=None)
    p_modo.add_argument("--base-config-version-id", default=None)
    p_modo.add_argument("--mostrar", action="store_true")
    p_modo.add_argument("--actor", default=None)
    for nombre, ayuda in (
        ("presupuesto-ciclo", "origen presupuestario nuevo (conserva metricas_listas, sin bids)"),
        ("presupuesto-recupera", "recupera lotes/autorizaciones (omite metricas_listas, sin bids)"),
    ):
        p = sub.add_parser(nombre, help=ayuda, allow_abbrev=False)
        p.add_argument("--platform", required=True, choices=plats)
        p.add_argument("--grupo-id", required=True, type=int)
        p.add_argument("--owner", default=None)
        p.add_argument("--decided-at", default=None)


def _corre_presupuesto_modo(args) -> int:
    if args.grupo_id <= 0:
        print("--grupo-id debe ser > 0", file=sys.stderr)
        return 2
    if args.mostrar:
        claves = ("ORBIT_DSN_ADMIN", "ORBIT_DSN_READ", "ORBIT_DSN_DECIDE")
        dsn = next((os.environ[k] for k in claves if os.environ.get(k)), None)
        if not dsn:
            print("sin DSN configurado para leer presupuesto-modo (fail-closed)", file=sys.stderr)
            return 2
        with connect(dsn) as conn:
            settings = presupuesto_io._settings_vigentes_db(conn)
        mp = presupuesto_io.modo_plataforma_desde_settings(settings, args.platform)
        mg = presupuesto_io.modo_grupo_desde_settings(settings, args.grupo_id)
        ef = presupuesto_io.modo_efectivo_presupuesto(settings, args.platform, args.grupo_id)
        print(
            f"platform={args.platform} grupo_id={args.grupo_id}"
            f" modo_plataforma={mp} modo_grupo={mg} efectivo={ef}"
        )
        return 0

    if args.modo is None or args.base_config_version_id is None:
        print("presupuesto-modo exige --modo y --base-config-version-id current", file=sys.stderr)
        return 2
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print("ORBIT_DSN_ADMIN no esta definido (fail-closed)", file=sys.stderr)
        return 2
    with connect(dsn) as conn:
        try:
            if args.base_config_version_id == "current":
                base_id = config_write.config_vigente_id(conn)
                if base_id is None:
                    print("no hay config_version vigente", file=sys.stderr)
                    return 2
            else:
                base_id = int(args.base_config_version_id)
            res = config_write.guarda_config(
                conn,
                platform=args.platform,
                base_config_version_id=base_id,
                ahora=dt.datetime.now(dt.UTC),
                actor=args.actor or "presupuesto-modo",
                presupuesto_modo=args.modo,
                presupuesto_grupo_id=args.grupo_id,
                presupuesto_grupo_modo=args.modo,
            )
        except config_write.EdicionVacia:
            print(
                f"platform={args.platform} grupo_id={args.grupo_id}"
                f" sin cambios (efectivo={args.modo})"
            )
            return 0
        except config_write.ConfigObsoleta as exc:
            print(f"config obsoleta: {scrub(str(exc))}", file=sys.stderr)
            return 1
        except (ValueError, config_write.SettingsInvalido) as exc:
            print(f"settings invalido: {scrub(str(exc))}", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"presupuesto-modo fallo: {scrub(str(exc))}", file=sys.stderr)
            return 1
    print(
        f"platform={args.platform} grupo_id={args.grupo_id}"
        f" efectivo={args.modo} config_version_id={res['config_version_id']}"
    )
    return 0


def _corre_presupuesto_operacion(
    args, *, forzar: bool, parse_decided_at: Callable[[str | None], dt.datetime]
) -> int:
    dsn = os.environ.get("ORBIT_DSN_DECIDE")
    if not dsn:
        print("ORBIT_DSN_DECIDE no esta definido (fail-closed)", file=sys.stderr)
        return 2
    try:
        decided_at = parse_decided_at(args.decided_at)
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 2
    owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
    try:
        with connect(dsn) as conn:
            if not forzar and not metricas_listas.guarda(conn, (args.platform,), forzar=False):
                return metricas_listas.salida_sin_metricas(f"presupuesto-ciclo {args.platform}")
            at = ciclo.atender_plataforma(
                conn,
                args.platform,
                owner=owner,
                ahora=decided_at,
                forzar=forzar,
                solo_presupuestos=True,
                grupo_presupuesto_id=args.grupo_id,
            )
    except ciclo.CicloOcupado as exc:
        print(f"ciclo ya en curso (exit 0): {scrub(str(exc))}", file=sys.stderr)
        return 0
    except Exception as exc:
        print(f"operacion de presupuesto fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    if at.ciclo is None:
        print(at.motivo or "sin_trabajo")
        return 0
    print(
        f"cycle_id={at.ciclo.cycle_id} status={at.ciclo.status}"
        f" decisions_count={at.ciclo.decisions_count}"
    )
    return 0


def despacho(parse_decided_at: Callable[[str | None], dt.datetime]) -> dict[str, Callable]:
    operacion = partial(_corre_presupuesto_operacion, parse_decided_at=parse_decided_at)
    return {
        "presupuesto-modo": _corre_presupuesto_modo,
        "presupuesto-ciclo": partial(operacion, forzar=False),
        "presupuesto-recupera": partial(operacion, forzar=True),
    }
