"""CLI de operacion de Orbit (ORBIT 03, task 3.3): `python -m app.cli`.

Envoltorio DELGADO: cada subcomando invoca EXACTAMENTE el mismo camino que ya
existe — `cycle` llama a `atender_plataforma` en `app.cycle.py` (con su MISMO
claim/job_key/envelope; el job_key del lock es COMPARTIDO entre cron y CLI
via `app.cycle.job_key_de`, una sola fuente; si hoy ya hubo decision y no
queda nada por completar, no abre ciclo), `ingest` delega a los mains
de los pipelines de `app/ads/` (structure/diario, con su ORBIT_DSN_INGEST y
su contabilidad de ingest_run), de `app/costs.py` / `app/listings.py` /
`app/fx.py` / `app/ledger.py` (ORBIT 06: costos, listings, FX y ledger
desde snapshot SQLite), y
`goals set` despacha a `app.goals_write.edita_goal` (ORBIT 04 3.2: el UNICO
camino de escritura de ads_optimizer_goal, con su ORBIT_DSN_ADMIN).
PROHIBIDO duplicar logica: aqui no vive NINGUNA regla de decision ni de
ingesta, solo el despacho a los caminos existentes. El disparo manual del
ciclo en PR1 ES este CLI via ssh (no hay `/run` en la API; hallazgo
Security del plan).

Exit codes: 0 exito — `cycle` con CicloOcupado TAMBIEN sale 0: el claim del
lock lo garantiza, el trabajo ya esta en curso (cron + manual coincidiendo),
no es un fallo de esta corrida; 1 fallo (el error va scrubbado: jamas un
secreto en la salida; para `goals set`, goal inexistente); 2 config ausente o
uso invalido (patron de los mains de app.ads: DSN sin definir -> mensaje
claro y fail-closed; edicion de goal invalida). 75 espera: las metricas de
ayer aun pueden llegar (el cron no lo cuenta como fallo); desde el fin de
intentos la guarda sale 1 para que el cron avise.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sys
from decimal import Decimal

from app import (
    cli_bids,
    cli_envios,
    cli_productos,
    cobertura,
    costs,
    estimacion_ingest,
    fx,
    goals_write,
    ledger,
    listings,
    reputacion,
    reputacion_alertas,
)
from app import cycle as ciclo
from app.ads import salud as ads_salud
from app.ads import structure
from app.db import connect
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.redaction import scrub
from app.spapi import inventario as spapi_inventario
from app.spapi import listings as spapi_listings
from app.spapi import orders as spapi_orders
from app.spapi import pricing as spapi_pricing
from app.spapi import vigilante as spapi_vigilante

TOLERANCIA_RELOJ = dt.timedelta(minutes=5)


def _parse_decided_at(texto: str | None, *, ahora: dt.datetime | None = None) -> dt.datetime:
    """Reloj de las decisiones: `--decided-at` ISO 8601 tz-aware no futuro, o ahora UTC.

    El contrato de `corre_ciclo` exige tz-aware (un naive evaluaria segun la
    TZ local; windows.goals lo rechazan ruidosamente): el CLI lo valida ANTES
    con mensaje claro, normaliza a UTC y rechaza fechas mas alla de
    `ahora + TOLERANCIA_RELOJ`.
    """
    ahora = dt.datetime.now(dt.UTC) if ahora is None else ahora
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    ahora = ahora.astimezone(dt.UTC)
    if texto is None:
        return ahora
    try:
        momento = dt.datetime.fromisoformat(texto)
    except ValueError:
        raise ValueError(f"--decided-at no es una fecha ISO 8601 valida: {texto!r}") from None
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ValueError(
            "--decided-at debe ser tz-aware (UTC): un naive evaluaria segun la TZ local"
        )
    momento = momento.astimezone(dt.UTC)
    if momento > ahora + TOLERANCIA_RELOJ:
        raise ValueError(
            f"--decided-at no puede ir en el futuro: llegó {momento.isoformat()} y ahora es "
            f"{ahora.isoformat()} (UTC). Un reloj adelantado liberaría cortes en veto y "
            "cortaría sin madurez."
        )
    return momento


def _cycle(args) -> int:
    """`cycle`: el MISMO camino del orquestador (mismo claim/job_key/envelope)."""
    dsn = os.environ.get("ORBIT_DSN_DECIDE")
    if not dsn:
        print(
            "ORBIT_DSN_DECIDE no esta definido: no se puede decidir (fail-closed)",
            file=sys.stderr,
        )
        return 2
    try:
        decided_at = _parse_decided_at(args.decided_at)
    except ValueError as exc:
        # Error de USO del operador (config), no un fallo del ciclo: exit 2
        # igual que un argumento invalido de argparse.
        print(f"{exc}", file=sys.stderr)
        return 2
    try:
        owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
        conn = connect(dsn)
        try:
            # Guardas de ingesta-01 A.3: sin metricas de ayer no hay ciclo
            # (decidir sobre datos viejos es peor que esperar), y una
            # plataforma con ciclo cerrado hoy no repite. --forzar salta
            # ambas para la corrida manual.
            from app import metricas_listas

            if not metricas_listas.guarda(conn, (args.platform,), forzar=args.forzar):
                return metricas_listas.salida_sin_metricas(f"cycle {args.platform}")
            # `atender_plataforma` es la operacion completa del horario
            # (ARREGLOS 05 A): toma el claim y decide entre un origen nuevo,
            # un ejecutor que completa lo pendiente del origen de hoy, o nada.
            # El CLI no consulta guardas de ciclo por su cuenta: la edad de un
            # `running` o el estado `degraded` ya no deciden nada.
            atencion = ciclo.atender_plataforma(
                conn, args.platform, owner=owner, ahora=decided_at, forzar=args.forzar
            )
            resultado = atencion.ciclo
        finally:
            conn.close()
    except ciclo.CicloOcupado as exc:
        # Condicion esperada de concurrencia, no un fallo (ver docstring).
        print(f"ciclo ya en curso (exit 0): {scrub(str(exc))}", file=sys.stderr)
        return 0
    except Exception as exc:
        print(
            "ciclo fallo (el envelope quedo sellado 'failed' cuando fue posible): "
            f"{scrub(str(exc))}",
            file=sys.stderr,
        )
        return 1
    if resultado is None:
        print(atencion.motivo)
        return 0
    print(f"== Ciclo del optimizador ({ciclo.job_key_de(args.platform)}) ==")
    print(
        f"cycle_id={resultado.cycle_id} status={resultado.status} "
        f"decisions_count={resultado.decisions_count}"
    )
    if resultado.resume_of is not None:
        print(f"recupera_el_ciclo={resultado.resume_of}")
    if resultado.status != "done":
        # El operador manual del ciclo necesita el PORQUE de un skipped/
        # degraded sin tragar el JSON entero (observacion reviewer 3.2).
        try:
            notas = json.loads(resultado.notes)
        except (ValueError, TypeError):
            print(f"notas: {resultado.notes[:200]}")
        else:
            motivo = notas.get("motivo_skip") or notas.get("error")
            print(f"motivo: {motivo or 'ver notes del ciclo'}")
    return 0


def _reputacion_alertas(args) -> int:
    """`reputacion alertas`: evaluacion A.5 (app/reputacion_alertas).

    Envoltorio delgado: sin logica, solo despacho a ejecuta_alertas.
    """
    return reputacion_alertas.ejecuta_alertas(
        fecha=args.fecha,
        dry_run=args.dry_run,
    )


def _meli_ads_evaluar() -> int:
    """`meli-ads-evaluar`: UN ciclo de propuestas de MeLi Ads (`ORBIT_DSN_DECIDE`).

    Envoltorio delgado: cero reglas aqui. Sin DSN -> exit 2 fail-closed; un
    fallo de la corrida -> exit 1; exito (incluido `off` y la abstencion por
    ingesta desactualizada) -> exit 0.
    """
    dsn = os.environ.get("ORBIT_DSN_DECIDE")
    if not dsn:
        print(
            "ORBIT_DSN_DECIDE no esta definido: no se puede evaluar MeLi Ads (fail-closed)",
            file=sys.stderr,
        )
        return 2
    try:
        from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads

        conn = connect(dsn)
        try:
            resumen = ejecutar_ciclo_meli_ads(conn, ahora=dt.datetime.now(dt.UTC))
        finally:
            conn.close()
    except Exception as exc:
        print(f"ciclo de MeLi Ads fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    print(f"== Propuestas de Mercado Libre Ads (modo {resumen['modo']}) ==")
    print(f"fecha_corte={resumen['fecha_corte']} evaluacion_id={resumen['evaluacion_id']}")
    print(
        f"propuestas={resumen['propuestas']} cierres={resumen['cierres']}"
        f" mediciones_14d={resumen['mediciones']}"
    )
    if resumen["abstiene"]:
        print(f"abstiene: {resumen['abstiene']}")
    return 0


def _meli_ads_modo(args) -> int:
    """`meli-ads-modo --modo off|shadow|live`: unico escritor del modo.

    Escribe con `ORBIT_DSN_ADMIN` por `app.meli_ads.modo.cambia_modo_meli_ads`
    (candado compartido con el ciclo). Sin DSN -> exit 2; modo invalido -> 2.
    """
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print(
            "ORBIT_DSN_ADMIN no esta definido: no se puede cambiar el modo (fail-closed)",
            file=sys.stderr,
        )
        return 2
    try:
        from app.meli_ads.modo import ModoInvalido, cambia_modo_meli_ads

        conn = connect(dsn)
        try:
            resultado = cambia_modo_meli_ads(
                conn,
                modo=args.modo,
                actor=args.actor or f"{socket.gethostname()}:{os.getpid()}",
                razon=args.razon or "",
                ahora=dt.datetime.now(dt.UTC),
            )
        finally:
            conn.close()
    except ModoInvalido as exc:
        print(f"modo invalido (exit 2): {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"cambio de modo de MeLi Ads fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    if not resultado["cambio"]:
        print(f"el modo de MeLi Ads ya era {resultado['modo']}: nada que escribir")
        return 0
    print(f"modo de MeLi Ads: {resultado['modo']} (cerradas shadow={resultado['cerradas']})")
    return 0


def _meli_campanas_mapa(args) -> int:
    """`meli-campanas-mapa`: unico escritor del mapa (con `ORBIT_DSN_ADMIN`)."""
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print("ORBIT_DSN_ADMIN no esta definido (fail-closed)", file=sys.stderr)
        return 2
    from app.config_write import (
        ConfigObsoleta,
        SettingsInvalido,
        config_vigente_id,
        guarda_config,
    )
    from app.meli_ads import campanas as campanas_meli

    crudo = {
        "alto": {"campaign_id": args.alto[0], "roas": args.alto[1]},
        "medio": {"campaign_id": args.medio[0], "roas": args.medio[1]},
        "corte_sube": args.corte_sube,
        "corte_baja": args.corte_baja,
    }
    try:
        campanas_meli.construye_mapa(crudo)
        conn = connect(dsn)
        try:
            base = config_vigente_id(conn)
            if base is None:
                print("no hay config_version vigente (exit 2)", file=sys.stderr)
                return 2
            resultado = guarda_config(
                conn,
                platform="meli",
                base_config_version_id=base,
                ahora=dt.datetime.now(dt.UTC),
                actor=args.actor or f"{socket.gethostname()}:{os.getpid()}",
                meli_campanas=crudo,
            )
        finally:
            conn.close()
    except (ValueError, SettingsInvalido, ConfigObsoleta) as exc:
        print(f"mapa de campanas rechazado (exit 2): {scrub(str(exc))}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - el CLI traduce a exit 1 scrubeado
        print(f"guardado del mapa fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    print(f"mapa: {args.alto[0]} / {args.medio[0]} (config {resultado['config_version_id']})")
    return 0


def _reputacion_snapshot(args) -> int:
    """`reputacion snapshot`: ingesta A.2 por el unico camino (app/reputacion).

    Envoltorio delgado: sin logica, solo despacho a ejecuta_snapshot.
    """
    return reputacion.ejecuta_snapshot(
        fuente=args.fuente,
        fecha=args.fecha,
        dry_run=args.dry_run,
    )


def _ingest(args, rest: list[str]) -> int:
    """`ingest`: delega a los mains de los pipelines (el mismo camino, cero
    logica duplicada; cada pipeline exige su propio ORBIT_DSN_INGEST y sella
    su ingest_run). argparse ya valido `pipeline` contra las choices.
    `structure` no define ninguna opcion: tokens extra ahi son un error del
    operador."""
    if args.pipeline == "structure":
        if rest:
            print(f"argumentos desconocidos para 'ingest structure': {rest}", file=sys.stderr)
            return 2
        return structure.main()
    if args.pipeline == "diario":
        # ingesta-01 A.2: metricas + productos + placements en UNA descarga
        # (tres ingest_run, reintentos del dia con --solo-faltantes).
        from app.ads.diario import main as diario_main

        return diario_main(rest)
    if args.pipeline == "costs":
        # ORBIT 06 0.1: costos de contabilidad (snapshot SQLite via --sqlite;
        # runbook en docs/DEPLOY.md). Mismo patron que metrics: args al main.
        return costs.main(rest)
    if args.pipeline == "listings":
        # ORBIT 06 0.2: mapa de listings desde el bridge (snapshot SQLite del
        # bridge via --sqlite; runbook en docs/DEPLOY.md). Mismo patron.
        return listings.main(rest)
    if args.pipeline == "fx":
        # ORBIT 06 0.5: tipos de cambio desde contabilidad (snapshot SQLite
        # via --sqlite; runbook en docs/DEPLOY.md). Mismo patron.
        return fx.main(rest)
    if args.pipeline == "ledger":
        # ORBIT 06 0.6: ledger (ventas+cargos) desde contabilidad (snapshot
        # SQLite via --sqlite; runbook en docs/DEPLOY.md). Mismo patron.
        return ledger.main(rest)
    if args.pipeline == "meli-ads":
        # RESUMEN-ADS-01: campana/dia de MeLi Ads desde contabilidad (snapshot
        # SQLite via --sqlite; runbook en docs/DEPLOY.md). Mismo patron.
        from app.meli import ads_ingest

        return ads_ingest.main(rest)
    if args.pipeline == "meli-ads-detalle":
        # MELI ADS 01 (M2): Product Ads solo GET (metricas diarias + foto +
        # 30d) con ORBIT_DSN_INGEST; nunca escribe en MeLi.
        from app.meli_ads import ingesta as meli_ads_ingesta

        return meli_ads_ingesta.main(rest)
    if args.pipeline == "estimacion":
        # MARGEN ESTIMADO A.3: ofertas frescas + Product Fees desde bridge.
        return estimacion_ingest.main(rest)
    if args.pipeline == "spapi_orders":
        # SP-API 01 A.2: resumenes de Orders 2026-01-01 (--platform).
        return spapi_orders.main(rest)
    if args.pipeline == "spapi_pricing":
        # SP-API 01 A.3: pase de Pricing v0 con Buy Box (--platform).
        return spapi_pricing.main(rest)
    if args.pipeline == "spapi_listings":
        # SP-API 01 A.4: estado de Listings Items 2021-08-01 (--platform).
        return spapi_listings.main(rest)
    if args.pipeline == "spapi_inventario":
        # SP-API 01 A.4: recorrido de Inventario FBA v1 (--platform).
        return spapi_inventario.main(rest)
    if args.pipeline == "envios_meli":
        # ENVIOS 01: pedidos y envios de Mercado Libre, solo GET.
        from app.envios import meli_ingesta

        return meli_ingesta.main(rest)
    raise AssertionError(f"pipeline inalcanzable: {args.pipeline!r}")


def _decimal_arg(flag: str):
    """type de argparse para montos: Decimal exacto (regla 4, jamas float) con
    mensaje claro de USO (exit 2). Decimal lanza ArithmeticError, que argparse
    NO convierte en error de uso: hay que traducirla a ArgumentTypeError."""

    def _parse(texto: str) -> Decimal:
        try:
            return Decimal(texto)
        except ArithmeticError:
            raise argparse.ArgumentTypeError(
                f"--{flag} no es un numero valido: {texto!r}"
            ) from None

    return _parse


def _bool_arg(flag: str):
    """type de argparse para --enabled: true|false (case-insensitive)."""

    def _parse(texto: str) -> bool:
        t = texto.strip().lower()
        if t == "true":
            return True
        if t == "false":
            return False
        raise argparse.ArgumentTypeError(f"--{flag} acepta solo true|false, llego {texto!r}")

    return _parse


def _destino_arg(texto: str) -> tuple[str, Decimal]:
    """`ID:ROAS` de `meli-campanas-mapa`: campaign_id no vacio y Decimal exacto."""
    campaign_id, separador, roas = texto.partition(":")
    if not separador or not campaign_id.strip() or not roas.strip():
        raise argparse.ArgumentTypeError(f"esperaba ID:ROAS, llego {texto!r}")
    try:
        return campaign_id.strip(), Decimal(roas.strip())
    except ArithmeticError:
        raise argparse.ArgumentTypeError(f"ROAS invalido en {texto!r}") from None


# Orden de impresion de la fila editada (una linea por campo, updated_at
# visible: el sello de la edicion es parte del rastro).
_CAMPOS_GOAL = (
    "scope",
    "platform",
    "ad_entity_id",
    "target_acos_pct",
    "enabled",
    "bid_floor",
    "bid_ceiling",
    "bid_currency",
    "harvest_campaign_id",
    "harvest_ad_group_id",
    "harvest_default_bid",
    "mode",
    "created_at",
    "updated_at",
)


def _goals_set(args) -> int:
    """`goals set`: DESPACHA a goals_write.edita_goal (el UNICO camino de
    escritura de ads_optimizer_goal, regla 1; cero SQL aqui). Requiere
    ORBIT_DSN_ADMIN (los goals los escribe app_admin): sin DSN -> exit 2
    fail-closed (patron _cycle). `--mode live` exige ceremonia
    (`--acepto-mutacion-real --go "<literal>"`; sin NADA de ceremonia es
    dry-run con exit 0, a medias es exit 2); bajar no exige nada (kill
    switch). Exit codes sellados en goals_write: GoalInvalido = 2 (uso
    invalido), GoalInexistente = 1; la conexion se abre SOLO despues de
    validar los argumentos."""
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print(
            "ORBIT_DSN_ADMIN no esta definido: no se puede editar el goal (fail-closed)",
            file=sys.stderr,
        )
        return 2
    campos = {
        "target_acos_pct": args.target,
        "enabled": args.enabled,
        "bid_floor": args.floor,
        "bid_ceiling": args.ceiling,
        "harvest_campaign_id": args.harvest_campaign,
        "harvest_ad_group_id": args.harvest_ad_group,
        "harvest_default_bid": args.harvest_bid,
        "mode": args.mode,
    }
    if (
        not any(v is not None for v in campos.values())
        and not args.harvest_limpia
        and not args.limpia_target
    ):
        print(
            "goals set necesita al menos un campo a editar "
            "(--target/--limpia-target/--enabled/--floor/--ceiling/--harvest-*/--mode)",
            file=sys.stderr,
        )
        return 2
    if campos["mode"] == "live":
        # UN goal: el id es la autorizacion por conjunto (sin
        # --esperado/--huella). Sin NADA de ceremonia = dry-run (exit 0,
        # cero escritura, ni siquiera de otros campos combinados);
        # ceremonia a medias = error del operador (exit 2).
        if not args.acepto_mutacion_real and not args.go:
            print(f"goal {args.goal_id}: mode actual → live")
            print(
                "dry-run: sin ceremonia nada se escribio (repite con --acepto-mutacion-real --go)"
            )
            return 0
        if not (args.acepto_mutacion_real and args.go and args.go.strip()):
            print(
                "--mode live exige la ceremonia completa: --acepto-mutacion-real"
                ' --go "<literal del dueno>"',
                file=sys.stderr,
            )
            return 2
    try:
        conn = connect(dsn)
        try:
            fila = goals_write.edita_goal(
                conn,
                args.goal_id,
                harvest_limpia=args.harvest_limpia,
                limpia_target=args.limpia_target,
                updated_at=dt.datetime.now(dt.UTC),
                **campos,
            )
        finally:
            conn.close()
    except goals_write.GoalInvalido as exc:
        print(f"edicion invalida (exit 2): {exc}", file=sys.stderr)
        return 2
    except goals_write.GoalInexistente as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"edicion del goal fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    print(f"== Goal {fila['id']} actualizado ==")
    for campo in _CAMPOS_GOAL:
        valor = fila[campo]
        if hasattr(valor, "isoformat"):
            valor = valor.isoformat()
        print(f"{campo}={valor}")
    return 0


class _FaltaDsn(Exception):
    pass


def _conexion_decide():
    """`(conn, cerrar)` con `ORBIT_DSN_DECIDE` (fail-closed, sin DSN no hay nada)."""
    dsn = os.environ.get("ORBIT_DSN_DECIDE", "")
    if not dsn:
        raise _FaltaDsn("ORBIT_DSN_DECIDE")
    conn = connect(dsn, autocommit=True)
    return conn, conn.close


def _clientes_precio(platform: str):
    """`(lector, escritor, fees, limitador)` reales (costura testeable).

    La corrida no construye su cubo: quien llama lo inyecta (un cubo por
    plataforma; Pricing usa (1, 0.5/s)).
    """
    import time as _time

    if platform == "meli":
        from app.meli.client import ClienteMeli, MeliCredentials
        from app.meli.estimacion import CotizadorMeli
        from app.meli.write_client import MeliWriteClient

        creds = MeliCredentials.from_secrets_dir()
        lector_meli = ClienteMeli(creds)
        escritor_meli = MeliWriteClient(modo_confirmado="live", creds=creds)
        return lector_meli, escritor_meli, CotizadorMeli(lector_meli), None

    from app.estimacion_fees import ProductFeesClient
    from app.spapi.client import CuboTasa, SpapiClient
    from app.spapi.precio_write import construir_escritor

    lector = SpapiClient()
    escritor = construir_escritor(lector, platform)
    fees = ProductFeesClient()
    limitador = CuboTasa(sleep=_time.sleep, clock=_time.monotonic, capacidad=1, tasa=0.5)
    return lector, escritor, fees, limitador


def _precio(args: argparse.Namespace) -> int:
    """Comando `precio` (vive en `app/cli_precio.py` desde REPRICING 02 0.b)."""
    from app import cli_precio

    return cli_precio.main_precio(
        args,
        conexion_decide=_conexion_decide,
        clientes_precio=_clientes_precio,
        falta_dsn_cls=_FaltaDsn,
    )


def _construye_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description=(
            "Operacion de Orbit: `ingest` corre los pipelines de app/ads "
            "(estructura o metricas+search terms), `cycle` corre UN ciclo del "
            "optimizador por el MISMO camino que el cron (mismo claim/job_key/"
            "envelope) y `goals set` edita un goal del optimizador por el unico "
            "camino de escritura (app/goals_write)."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_ingest = sub.add_parser(
        "ingest",
        help=(
            "pipelines de ingesta (app/ads, app/costs, app/listings, app/fx,"
            " app/ledger, app/estimacion_ingest, app/spapi/orders, app/envios)"
        ),
    )
    p_ingest.add_argument(
        "pipeline",
        choices=(
            "structure",
            "diario",
            "costs",
            "listings",
            "fx",
            "ledger",
            "meli-ads",
            "meli-ads-detalle",
            "estimacion",
            "spapi_orders",
            "spapi_pricing",
            "spapi_listings",
            "spapi_inventario",
            "envios_meli",
        ),
        help=(
            "structure: sync de estructura;"
            " diario: metricas + productos + placements en UNA descarga"
            " (reintentos del dia con --solo-faltantes);"
            " costs: productos+costos desde contabilidad (--sqlite);"
            " listings: mapa de listings desde el bridge (--sqlite);"
            " fx: tipos de cambio desde contabilidad (--sqlite);"
            " ledger: ventas+cargos desde contabilidad (--sqlite);"
            " meli-ads: campana/dia de MeLi Ads desde contabilidad (--sqlite);"
            " meli-ads-detalle: Product Ads solo GET (--dias/--backfill-dias);"
            " estimacion: ofertas+fees desde bridge (--sqlite);"
            " spapi_orders: resumenes Orders SP-API (--platform);"
            " spapi_pricing: pase Pricing SP-API (--platform);"
            " spapi_listings: estado Listings SP-API (--platform);"
            " spapi_inventario: inventario FBA SP-API (--platform);"
            " envios_meli: pedidos y envios de Mercado Libre"
        ),
    )

    p_cycle = sub.add_parser(
        "cycle",
        help="corre UN ciclo del optimizador (el mismo camino que el cron de 4.2)",
    )
    p_cycle.add_argument(
        "--platform", required=True, choices=sorted(PLATAFORMAS_MONEDA), help="plataforma del ciclo"
    )
    p_cycle.add_argument(
        "--owner", default=None, help="identidad del proceso (default: hostname:pid)"
    )
    p_cycle.add_argument(
        "--decided-at",
        default=None,
        help="ISO 8601 tz-aware para el reloj de las decisiones (default: ahora UTC)",
    )
    p_cycle.add_argument(
        "--forzar",
        action="store_true",
        help="corre sin las guardas (metricas de ayer y ciclo ya cerrado hoy); uso manual",
    )

    p_goals = sub.add_parser(
        "goals",
        help="edicion amigable de goals del optimizador (ORBIT 04 3.2; requiere ORBIT_DSN_ADMIN)",
        # Sin abreviaturas: --targe NO puede interpretarse como --target y
        # editar con un valor mal tipeado (la edicion ESCRIBE config viva).
        allow_abbrev=False,
    )
    goals_sub = p_goals.add_subparsers(dest="subcomando", required=True)
    p_set = goals_sub.add_parser(
        "set", help="edita un goal por id (caminos no pasados quedan igual)", allow_abbrev=False
    )
    p_set.add_argument(
        "goal_id",
        type=int,
        help="id numerico del goal (el que lista GET /api/ads-optimizer/goals)",
    )
    p_set.add_argument(
        "--target", type=_decimal_arg("target"), default=None, help="target_acos_pct"
    )
    p_set.add_argument(
        "--limpia-target",
        action="store_true",
        help="pone target_acos_pct en NULL (el goal resuelve por margen_plataforma;"
        " no combina con --target)",
    )
    p_set.add_argument("--enabled", type=_bool_arg("enabled"), default=None, help="true|false")
    p_set.add_argument("--floor", type=_decimal_arg("floor"), default=None, help="bid_floor")
    p_set.add_argument("--ceiling", type=_decimal_arg("ceiling"), default=None, help="bid_ceiling")
    p_set.add_argument(
        "--harvest-campaign", default=None, help="harvest_campaign_id (terna harvest completa)"
    )
    p_set.add_argument(
        "--harvest-ad-group", default=None, help="harvest_ad_group_id (terna harvest completa)"
    )
    p_set.add_argument(
        "--harvest-bid", type=_decimal_arg("harvest-bid"), default=None, help="harvest_default_bid"
    )
    p_set.add_argument(
        "--harvest-limpia",
        action="store_true",
        help="pone los TRES campos de harvest en NULL (no combina con --harvest-*)",
    )
    p_set.add_argument(
        "--mode",
        choices=("off", "shadow", "live"),
        default=None,
        help=(
            "mode del goal: subir a live exige --acepto-mutacion-real --go"
            " (sin ellos es dry-run); bajar es el kill switch, sin ceremonia"
        ),
    )
    p_set.add_argument(
        "--acepto-mutacion-real",
        action="store_true",
        help="obligatorio (con --go) para escribir --mode live; sin el = dry-run",
    )
    p_set.add_argument(
        "--go", default=None, help="literal del dueno que autoriza --mode live (no vacio)"
    )

    p_report = sub.add_parser(
        "report",
        help="reportes de SOLO LECTURA (ORBIT 06 0.7: cobertura del gasto)",
    )
    p_report.add_argument(
        "reporte",
        choices=("cobertura",),
        help="cobertura: fraccion del gasto maduro costeable de punta a punta",
    )

    p_reput = sub.add_parser(
        "reputacion",
        help="reputacion v1 (REPUTACION 01 A.2; requiere ORBIT_DSN_INGEST)",
        allow_abbrev=False,
    )
    reput_sub = p_reput.add_subparsers(dest="subcomando", required=True)
    p_snap = reput_sub.add_parser(
        "snapshot",
        help="ingesta snapshots rating/count (+reviews MeLi)",
        allow_abbrev=False,
    )
    p_snap.add_argument("--fuente", required=True, choices=("meli",))
    p_snap.add_argument("--fecha", default=None, help="metric_date YYYY-MM-DD")
    p_snap.add_argument("--dry-run", action="store_true", help="red+planes, cero writes")
    p_alert = reput_sub.add_parser(
        "alertas",
        help="evalua alertas con lo ultimo en DB (requiere ORBIT_DSN_DECIDE)",
        allow_abbrev=False,
    )
    p_alert.add_argument("--fecha", default=None, help="hoy YYYY-MM-DD (default: hoy UTC)")
    p_alert.add_argument("--dry-run", action="store_true", help="evalua, cero writes")

    # Top-level a proposito (no bajo `ingest`): su linea de crontab no debe
    # contener `app.cli ingest` porque el instalador la borraria.
    sub.add_parser(
        "spapi_vigilante",
        help=(
            "vigilante del cron SP-API 05:00 UTC: avisa si la ventana no trae"
            " las 8 corridas en ingest_run (--desde/--hasta/--dry-run;"
            " requiere ORBIT_DSN_READ)"
        ),
    )
    sub.add_parser(
        "ads-salud",
        help="comprueba atraso de ingesta principal Ads y reintenta avisos pendientes",
    )
    sub.add_parser(
        "jev-senales",
        help="sella la senal Jev por busqueda-en-grupo (seco salvo --aplicar)",
    )
    sub.add_parser(
        "jev-vigia",
        add_help=False,
        help="avisa por Telegram si Jev esta encendido y no corre hace mas de 13 h",
    )
    sub.add_parser(
        "bloqueo-reconcilia",
        help="cierra intenciones huerfanas del bloqueo del dueno (ORBIT_DSN_ADMIN)",
    )
    from app import cli_precio

    cli_precio.registra(sub)
    cli_bids.registra(sub)
    cli_productos.registra(sub)
    cli_envios.registra(sub)

    # MELI ADS 01 (M4): evaluacion diaria y cambio de modo. Top-level como
    # `spapi_vigilante`: la linea de crontab no contiene `app.cli ingest`.
    sub.add_parser(
        "meli-ads-evaluar",
        help="UN ciclo de propuestas de MeLi Ads (requiere ORBIT_DSN_DECIDE)",
    )
    p_meli_modo = sub.add_parser(
        "meli-ads-modo",
        help="cambia el modo de propuestas de MeLi Ads (requiere ORBIT_DSN_ADMIN)",
        allow_abbrev=False,
    )
    p_meli_modo.add_argument(
        "--modo", required=True, choices=("off", "shadow", "live"), help="modo del subsistema"
    )
    p_meli_modo.add_argument("--actor", default=None, help="quien firma el cambio")
    p_meli_modo.add_argument("--razon", default=None, help="razon del cambio (queda en el label)")
    p_mapa = sub.add_parser(
        "meli-campanas-mapa",
        help="fija las campanas alto/medio de MeLi Ads (requiere ORBIT_DSN_ADMIN)",
        allow_abbrev=False,
    )
    p_mapa.add_argument("--alto", required=True, type=_destino_arg, help="ID:ROAS del grupo alto")
    p_mapa.add_argument("--medio", required=True, type=_destino_arg, help="ID:ROAS del grupo medio")
    p_mapa.add_argument("--corte-sube", type=_decimal_arg("corte-sube"), default=Decimal("40"))
    p_mapa.add_argument("--corte-baja", type=_decimal_arg("corte-baja"), default=Decimal("36"))
    p_mapa.add_argument("--actor", default=None, help="quien firma el cambio")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _construye_parser()
    args, rest = parser.parse_known_args(argv)
    if args.comando == "cycle":
        # El ciclo escribe decisiones: rechazar tokens extra evita correr
        # con un flag mal tipeado y el reloj equivocado.
        if rest:
            print(f"argumentos desconocidos para 'cycle': {rest}", file=sys.stderr)
            return 2
        return _cycle(args)
    if args.comando == "goals":
        # Mismo candado que cycle: un --targe mal tipeado NO puede ignorarse y
        # "editar" nada (la edicion ESCRIBE configuracion viva del optimizador).
        if rest:
            print(f"argumentos desconocidos para 'goals set': {rest}", file=sys.stderr)
            return 2
        return _goals_set(args)
    if args.comando == "report":
        # SOLO LECTURA: los args del reporte (--ventana-dias) van al main del
        # modulo, mismo patron que los pipelines de ingest.
        if args.reporte == "cobertura":
            return cobertura.main(rest)
        raise AssertionError(f"reporte inalcanzable: {args.reporte!r}")
    if args.comando == "reputacion":
        # Escribe DB: tokens extra SIEMPRE error del operador (patron cycle).
        if rest:
            print(f"argumentos desconocidos para 'reputacion': {rest}", file=sys.stderr)
            return 2
        if args.subcomando == "snapshot":
            return _reputacion_snapshot(args)
        if args.subcomando == "alertas":
            return _reputacion_alertas(args)
        raise AssertionError(f"subcomando inalcanzable: {args.subcomando!r}")
    if args.comando == "spapi_vigilante":
        # Los args (--desde/--hasta/--dry-run) los valida el main del
        # modulo (patron report): ventana invalida -> exit 2 ahi.
        return spapi_vigilante.main(rest)
    if args.comando == "meli-ads-evaluar":
        if rest:
            print(f"argumentos desconocidos para 'meli-ads-evaluar': {rest}", file=sys.stderr)
            return 2
        return _meli_ads_evaluar()
    if args.comando == "meli-ads-modo":
        if rest:
            print(f"argumentos desconocidos para 'meli-ads-modo': {rest}", file=sys.stderr)
            return 2
        return _meli_ads_modo(args)
    if args.comando == "ads-salud":
        return ads_salud.main(rest)
    if args.comando in ("jev-senales", "jev-vigia"):
        from app import jev_senales, jev_vigia

        return {"jev-senales": jev_senales, "jev-vigia": jev_vigia}[args.comando].main(rest)
    if args.comando == "bloqueo-reconcilia":
        from app import bloqueo_dueno_efecto

        return bloqueo_dueno_efecto.main(rest)
    escritores = {
        "precio": _precio,
        "productos-modo": cli_productos.corre,
        "envios-ventana": cli_envios.corre,
        "meli-campanas-mapa": _meli_campanas_mapa,
    }
    if args.comando in escritores:
        # Escriben decisiones, cambios o config: tokens extra SIEMPRE error
        # del operador (patron cycle).
        if rest:
            print(f"argumentos desconocidos para '{args.comando}': {rest}", file=sys.stderr)
            return 2
        return escritores[args.comando](args)
    if args.comando in cli_bids.COMANDOS:
        return cli_bids.despacha(args.comando, rest)
    return _ingest(args, rest)


if __name__ == "__main__":
    raise SystemExit(main())
