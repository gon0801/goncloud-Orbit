#!/usr/bin/env python3
"""Prototipo desechable AUTO-05. Solo stdlib, sin base, red ni Amazon."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Literal

D = Decimal
CENTAVO = D("0.01")
DIA = dt.date(2026, 12, 13)
Moneda = Literal["MXN", "USD"]
Modo = Literal["off", "shadow", "live"]


def q(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)


def texto(valor: Decimal) -> str:
    return f"{valor:.2f}"


def huella(valor: object) -> str:
    crudo = json.dumps(valor, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(crudo.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Dinero:
    valor: Decimal
    moneda: Moneda

    def __post_init__(self) -> None:
        if self.valor != q(self.valor):
            raise ValueError("el dinero del prototipo debe estar en centavos")

    def texto(self) -> str:
        return f"{texto(self.valor)} {self.moneda}"


@dataclass(frozen=True)
class Evidencia:
    corte: dt.date
    madura: bool
    fresca: bool
    dias_topada: int | None
    utilizacion: Decimal | None
    acos: Decimal | None
    target: Decimal
    pedidos: int | None
    contenido: str

    def clave(self) -> dict:
        return {
            "corte": self.corte.isoformat(),
            "dias_topada": self.dias_topada,
            "utilizacion": None if self.utilizacion is None else str(self.utilizacion),
            "acos": None if self.acos is None else str(self.acos),
            "target": str(self.target),
            "pedidos": self.pedidos,
            "contenido": self.contenido,
        }


@dataclass(frozen=True)
class Campana:
    cid: str
    grupo: str
    presupuesto: Dinero | None
    revision: str
    evidencia: Evidencia | None
    piso: Decimal
    techo: Decimal
    activa: bool = True
    dueno: str = "auto05"


@dataclass(frozen=True)
class Limites:
    cambio_max: Decimal
    total_max: Decimal


LIMITES = {
    "MXN": Limites(D("100"), D("2000")),
    "USD": Limites(D("10"), D("200")),
}


@dataclass(frozen=True)
class Cambio:
    cid: str
    antes: Dinero
    despues: Dinero
    revision_base: str

    @property
    def delta(self) -> Decimal:
        return self.despues.valor - self.antes.valor


@dataclass(frozen=True)
class Lote:
    lid: str
    tipo: str
    grupo: str
    moneda: Moneda
    evidencia: str
    modo_origen: Modo
    cambios: tuple[Cambio, ...]
    total_antes: Dinero
    total_despues: Dinero


@dataclass(frozen=True)
class Decision:
    lote: Lote | None
    motivo: str


@dataclass
class Estado:
    actual: dict[str, Campana]
    planes: dict[str, Lote]
    liberados_live: set[str]
    confirmaciones: dict[tuple[str, str], str]
    pendientes: set[tuple[str, str]]
    intentos: list[tuple[str, str, str]]
    evidencia_consumida: set[tuple[str, Moneda, str]]
    abiertos: dict[str, str]
    resultados: dict[str, str]
    auth_bloqueado: bool = False


def estado(campanas: list[Campana]) -> Estado:
    return Estado(
        actual={c.cid: c for c in campanas},
        planes={},
        liberados_live=set(),
        confirmaciones={},
        pendientes=set(),
        intentos=[],
        evidencia_consumida=set(),
        abiertos={},
        resultados={},
    )


def evidencia(
    contenido: str = "E1",
    *,
    buena: bool,
    corte: dt.date = dt.date(2026, 12, 3),
) -> Evidencia:
    return Evidencia(
        corte=corte,
        madura=True,
        fresca=True,
        dias_topada=5 if buena else 0,
        utilizacion=D("0.96") if buena else D("0.55"),
        acos=D("0.25") if buena else D("0.60"),
        target=D("0.35"),
        pedidos=4 if buena else 1,
        contenido=contenido,
    )


def campana(
    cid: str,
    grupo: str,
    moneda: Moneda,
    monto: str,
    *,
    buena: bool,
    contenido: str = "E1",
) -> Campana:
    limite = LIMITES[moneda]
    return Campana(
        cid=cid,
        grupo=grupo,
        presupuesto=Dinero(D(monto), moneda),
        revision=f"{cid}-r1",
        evidencia=evidencia(contenido, buena=buena),
        piso=D("1"),
        techo=limite.total_max,
    )


def par(grupo: str, moneda: Moneda, contenido: str = "E1") -> list[Campana]:
    if moneda == "MXN":
        return [
            campana(f"{grupo}-TOPE", grupo, moneda, "100.05", buena=True, contenido=contenido),
            campana(f"{grupo}-DON", grupo, moneda, "200.03", buena=False, contenido=contenido),
        ]
    return [
        campana(f"{grupo}-TOPE", grupo, moneda, "10.01", buena=True, contenido=contenido),
        campana(f"{grupo}-DON", grupo, moneda, "20.01", buena=False, contenido=contenido),
    ]


def total_estado(memoria: Estado, moneda: Moneda) -> str:
    return total(list(memoria.actual.values()), moneda).texto()


def total_grupo_estado(memoria: Estado, campanas: list[Campana], grupo: str, moneda: Moneda) -> str:
    return total([memoria.actual[c.cid] for c in campanas if c.grupo == grupo], moneda).texto()


def clave_evidencia(campanas: list[Campana]) -> str:
    return huella({c.cid: c.evidencia.clave() if c.evidencia else None for c in campanas})


def total(campanas: list[Campana], moneda: Moneda) -> Dinero:
    if any(c.presupuesto is None for c in campanas):
        raise ValueError("total desconocido")
    return Dinero(q(sum((c.presupuesto.valor for c in campanas if c.presupuesto), D("0"))), moneda)


def _lote(
    tipo: str,
    grupo: str,
    moneda: Moneda,
    evidencia_clave: str,
    modo: Modo,
    cambios: list[Cambio],
    antes: Dinero,
    despues: Dinero,
) -> Lote:
    ordenados = tuple(sorted(cambios, key=lambda c: c.cid))
    lid = huella(
        {
            "tipo": tipo,
            "grupo": grupo,
            "moneda": moneda,
            "evidencia": evidencia_clave,
            "modo_origen": modo,
            "cambios": [
                [c.cid, c.antes.valor, c.despues.valor, c.revision_base] for c in ordenados
            ],
        }
    )
    return Lote(lid, tipo, grupo, moneda, evidencia_clave, modo, ordenados, antes, despues)


def planear(
    memoria: Estado,
    campanas: list[Campana],
    grupo: str,
    moneda: Moneda,
    modo: Modo,
    politica: str = "safe",
) -> Decision:
    if modo == "off":
        return Decision(None, "off_sin_lote")
    seleccion = sorted((c for c in campanas if c.grupo == grupo), key=lambda c: c.cid)
    if not seleccion:
        return Decision(None, "grupo_vacio")
    if any(c.presupuesto and c.presupuesto.moneda != moneda for c in seleccion):
        return Decision(None, "grupo_o_moneda_mezclado")
    if any(c.presupuesto is None for c in seleccion):
        return Decision(None, "total_desconocido")
    clave = clave_evidencia(seleccion)
    if politica == "safe":
        if any(
            lote.grupo == grupo and lote.moneda == moneda
            for lid, lote in memoria.planes.items()
            if lid in memoria.abiertos
        ):
            return Decision(None, "lote_abierto_requiere_reconciliacion")
        if (grupo, moneda, clave) in memoria.evidencia_consumida:
            return Decision(None, "evidencia_ya_consumida")
    elegibles = []
    for c in seleccion:
        e = c.evidencia
        if not c.activa or c.dueno != "auto05" or e is None:
            continue
        if not e.madura or not e.fresca or (DIA - e.corte).days < 10:
            continue
        elegibles.append(c)
    receptores = sorted(
        (
            c
            for c in elegibles
            if c.evidencia
            and c.evidencia.dias_topada is not None
            and c.evidencia.dias_topada >= 3
            and c.evidencia.pedidos is not None
            and c.evidencia.pedidos >= 2
            and c.evidencia.acos is not None
            and c.evidencia.acos <= c.evidencia.target
        ),
        key=lambda c: (c.evidencia.acos, -c.evidencia.dias_topada, c.cid),
    )
    ids_receptores = {c.cid for c in receptores}
    donantes = sorted(
        (
            c
            for c in elegibles
            if c.cid not in ids_receptores
            and c.evidencia
            and c.evidencia.utilizacion is not None
            and (
                c.evidencia.utilizacion <= D("0.70")
                or (c.evidencia.acos is not None and c.evidencia.acos > c.evidencia.target)
            )
        ),
        key=lambda c: (c.evidencia.utilizacion, c.cid),
    )
    if not receptores:
        return Decision(None, "sin_receptora")
    if not donantes:
        return Decision(None, "sin_donante")
    receptor = receptores[0]
    donante = next(c for c in donantes if c.cid != receptor.cid)
    assert receptor.presupuesto and donante.presupuesto
    limite = LIMITES[moneda]
    subida = min(
        q(receptor.presupuesto.valor * D("0.10")),
        q(receptor.techo - receptor.presupuesto.valor),
        limite.cambio_max,
    )
    bajada = min(
        q(donante.presupuesto.valor * D("0.10")),
        q(donante.presupuesto.valor - donante.piso),
        limite.cambio_max,
    )
    movimiento = q(max(D("0"), min(subida, bajada)))
    if movimiento <= 0:
        return Decision(None, "limites_sin_capacidad")
    antes = total(seleccion, moneda)
    if antes.valor > limite.total_max:
        return Decision(None, "total_actual_sobre_limite")
    cambios = [
        Cambio(
            receptor.cid,
            receptor.presupuesto,
            Dinero(q(receptor.presupuesto.valor + movimiento), moneda),
            receptor.revision,
        ),
        Cambio(
            donante.cid,
            donante.presupuesto,
            Dinero(q(donante.presupuesto.valor - movimiento), moneda),
            donante.revision,
        ),
    ]
    despues = total(
        [
            replace(
                c,
                presupuesto=next(
                    (cambio.despues for cambio in cambios if cambio.cid == c.cid), c.presupuesto
                ),
            )
            for c in seleccion
        ],
        moneda,
    )
    if politica == "safe" and antes != despues:
        raise AssertionError("redistribucion cambio el total")
    lote = _lote("redistribucion", grupo, moneda, clave, modo, cambios, antes, despues)
    memoria.planes[lote.lid] = lote
    if modo == "live":
        memoria.liberados_live.add(lote.lid)
    return Decision(lote, f"mueve_{texto(movimiento)}_{moneda}_un_par")


def _revision_escrita(lote: Lote, cambio: Cambio) -> str:
    return f"{cambio.revision_base}>{lote.lid}:{cambio.cid}"


def _invalida(memoria: Estado, cambio: Cambio) -> bool:
    actual = memoria.actual[cambio.cid]
    return actual.revision != cambio.revision_base or actual.presupuesto != cambio.antes


def _resultado(memoria: Estado, lote: Lote, estado_lote: str, antes: int) -> str:
    memoria.resultados[lote.lid] = estado_lote
    if estado_lote in {"incierto", "compensacion_pendiente", "detenido_auth", "reconciliado"}:
        memoria.abiertos[lote.lid] = estado_lote
    else:
        memoria.abiertos.pop(lote.lid, None)
    return f"estado={estado_lote} intentos_nuevos={len(memoria.intentos) - antes}"


def aplicar(
    memoria: Estado,
    lote: Lote,
    *,
    fallo_en: str | None = None,
    fallo: str = "timeout",
    manual_en: str | None = None,
) -> str:
    antes = len(memoria.intentos)
    if lote.modo_origen != "live" or lote.lid not in memoria.liberados_live:
        return "estado=rechazado_plan_shadow intentos_nuevos=0"
    if memoria.auth_bloqueado:
        return "estado=detenido_auth intentos_nuevos=0"
    previo = memoria.resultados.get(lote.lid)
    if previo in {"confirmado", "incierto", "compensacion_pendiente", "detenido_auth", "rechazado"}:
        return f"estado={previo} replay_sin_intentos"
    for cambio in lote.cambios:
        if (lote.lid, cambio.cid) not in memoria.confirmaciones and _invalida(memoria, cambio):
            return _resultado(memoria, lote, "invalidado", antes)
    for cambio in sorted(lote.cambios, key=lambda c: (c.delta > 0, c.cid)):
        clave = (lote.lid, cambio.cid)
        if clave in memoria.confirmaciones:
            continue
        if cambio.cid == manual_en:
            memoria.actual[cambio.cid] = replace(
                memoria.actual[cambio.cid],
                presupuesto=Dinero(D("144"), lote.moneda),
                revision="humano-posterior",
            )
        if _invalida(memoria, cambio):
            estado_lote = "compensacion_pendiente" if memoria.confirmaciones else "invalidado"
            return _resultado(memoria, lote, estado_lote, antes)
        memoria.evidencia_consumida.add((lote.grupo, lote.moneda, lote.evidencia))
        memoria.intentos.append((lote.lid, cambio.cid, fallo if cambio.cid == fallo_en else "ok"))
        if cambio.cid == fallo_en and fallo in {"401", "403"}:
            memoria.pendientes.add(clave)
            memoria.auth_bloqueado = True
            return _resultado(memoria, lote, "detenido_auth", antes)
        if cambio.cid == fallo_en and fallo in {"timeout", "429", "500", "readback_ambiguo"}:
            actual = memoria.actual[cambio.cid]
            memoria.actual[cambio.cid] = replace(
                actual,
                presupuesto=cambio.despues,
                revision=_revision_escrita(lote, cambio),
            )
            memoria.pendientes.add(clave)
            return _resultado(memoria, lote, "incierto", antes)
        if cambio.cid == fallo_en and fallo.startswith("4"):
            estado_lote = "compensacion_pendiente" if memoria.confirmaciones else "rechazado"
            return _resultado(memoria, lote, estado_lote, antes)
        actual = memoria.actual[cambio.cid]
        revision = _revision_escrita(lote, cambio)
        memoria.actual[cambio.cid] = replace(actual, presupuesto=cambio.despues, revision=revision)
        memoria.confirmaciones[clave] = revision
    return _resultado(memoria, lote, "confirmado", antes)


def reconciliar(memoria: Estado, lote: Lote) -> str:
    antes = len(memoria.intentos)
    for cambio in lote.cambios:
        clave = (lote.lid, cambio.cid)
        if clave not in memoria.pendientes:
            continue
        actual = memoria.actual[cambio.cid]
        if actual.presupuesto == cambio.despues and actual.revision == _revision_escrita(
            lote, cambio
        ):
            memoria.pendientes.remove(clave)
            memoria.confirmaciones[clave] = actual.revision
        else:
            return _resultado(memoria, lote, "compensacion_pendiente", antes)
    if all((lote.lid, c.cid) in memoria.confirmaciones for c in lote.cambios):
        return _resultado(memoria, lote, "confirmado", antes)
    return _resultado(memoria, lote, "reconciliado", antes)


def revertir(memoria: Estado, original: Lote, actor: str) -> str:
    if (
        any(lid == original.lid for lid, _cid in memoria.pendientes)
        or memoria.resultados.get(original.lid) == "incierto"
    ):
        return "reversa=rechazada_primero_reconciliar"
    cambios = []
    for cambio in original.cambios:
        revision = memoria.confirmaciones.get((original.lid, cambio.cid))
        if revision is None:
            continue
        cambios.append(Cambio(cambio.cid, cambio.despues, cambio.antes, revision))
    if not cambios:
        return "reversa=rechazada_sin_efectos_confirmados"
    grupo_actual = [
        c
        for c in memoria.actual.values()
        if c.grupo == original.grupo and c.presupuesto and c.presupuesto.moneda == original.moneda
    ]
    antes = total(grupo_actual, original.moneda)
    despues = Dinero(q(antes.valor + sum((c.delta for c in cambios), D("0"))), original.moneda)
    reverso = _lote(
        "reversa",
        original.grupo,
        original.moneda,
        f"reversa:{original.lid}:{actor}",
        "live",
        cambios,
        antes,
        despues,
    )
    memoria.planes[reverso.lid] = reverso
    memoria.liberados_live.add(reverso.lid)
    resultado = aplicar(memoria, reverso)
    if resultado.startswith("estado=confirmado"):
        memoria.resultados[original.lid] = "revertido"
        memoria.abiertos.pop(original.lid, None)
    return resultado


@dataclass(frozen=True)
class AutorizacionTotal:
    actor: str
    grupo: str
    moneda: Moneda
    vence: dt.date
    total: Decimal
    destinos: dict[str, Decimal]


def cambio_total(
    memoria: Estado,
    campanas: list[Campana],
    autorizacion: AutorizacionTotal,
) -> Decision:
    grupo = campanas[0].grupo
    moneda = campanas[0].presupuesto.moneda
    if (
        autorizacion.grupo != grupo
        or autorizacion.moneda != moneda
        or autorizacion.vence < DIA
        or set(autorizacion.destinos) != {c.cid for c in campanas}
    ):
        return Decision(None, "autorizacion_invalida_o_vencida")
    antes = total(campanas, moneda)
    cambios = []
    for c in campanas:
        assert c.presupuesto
        destino = q(autorizacion.destinos[c.cid])
        if not c.piso <= destino <= c.techo:
            return Decision(None, "destino_fuera_de_limites")
        cambios.append(Cambio(c.cid, c.presupuesto, Dinero(destino, moneda), c.revision))
    despues = Dinero(q(sum(autorizacion.destinos.values(), D("0"))), moneda)
    if despues.valor != q(autorizacion.total) or despues.valor > LIMITES[moneda].total_max:
        return Decision(None, "destinos_no_suman_autorizacion")
    lote = _lote(
        "cambio_total",
        grupo,
        moneda,
        f"autorizacion:{autorizacion.actor}:{autorizacion.vence}",
        "live",
        [c for c in cambios if c.delta != 0],
        antes,
        despues,
    )
    memoria.planes[lote.lid] = lote
    memoria.liberados_live.add(lote.lid)
    return Decision(lote, f"total_autorizado_por_{autorizacion.actor}")


@dataclass(frozen=True)
class GastoIntradia:
    monto: Dinero | None
    observado_el: dt.datetime | None
    dia_perfil: dt.date


def pacing(
    campana_actual: Campana,
    apertura: Dinero,
    gasto: GastoIntradia,
    ahora: dt.datetime,
) -> Decision:
    if campana_actual.dueno != "auto05":
        return Decision(None, "conflicto_dayparting")
    if gasto.monto is None or gasto.observado_el is None:
        return Decision(None, "sin_gasto_intradia")
    if (
        gasto.monto.moneda != apertura.moneda
        or gasto.dia_perfil != ahora.date()
        or not dt.timedelta(0) <= ahora - gasto.observado_el <= dt.timedelta(minutes=15)
    ):
        return Decision(None, "gasto_stale_u_otro_dia")
    minuto = D(ahora.hour * 60 + ahora.minute)
    if not 0 < minuto < 1440:
        return Decision(None, "fuera_de_ventana")
    proyeccion = gasto.monto.valor * D(1440) / minuto
    if proyeccion <= apertura.valor * D("1.10"):
        return Decision(None, "dentro_de_holgura")
    destino = max(gasto.monto.valor, campana_actual.piso).quantize(CENTAVO, rounding=ROUND_CEILING)
    assert campana_actual.presupuesto
    if destino >= campana_actual.presupuesto.valor:
        return Decision(None, "pacing_no_aumenta")
    cambio = Cambio(
        campana_actual.cid,
        campana_actual.presupuesto,
        Dinero(destino, apertura.moneda),
        campana_actual.revision,
    )
    clave = huella({"gasto": gasto.monto.valor, "observado_el": gasto.observado_el})
    lote = _lote(
        "pacing",
        campana_actual.grupo,
        apertura.moneda,
        clave,
        "shadow",
        [cambio],
        apertura,
        Dinero(destino, apertura.moneda),
    )
    return Decision(lote, "pacing_shadow_solo_gasto_y_tiempo")


def imprime_plan(decision: Decision) -> None:
    print(f"  decision={decision.motivo}")
    if decision.lote is None:
        print("  escrituras=0")
        return
    lote = decision.lote
    print(
        f"  lote={lote.lid} tipo={lote.tipo} modo={lote.modo_origen} "
        f"total={lote.total_antes.texto()}->{lote.total_despues.texto()}"
    )
    for c in lote.cambios:
        print(f"  {c.cid}:{c.antes.texto()}->{c.despues.texto()}")


def esc_mxn_usd() -> None:
    campanas = par("MX", "MXN") + par("US", "USD", "US-E1")
    memoria = estado(campanas)
    for grupo, moneda in (("MX", "MXN"), ("US", "USD")):
        decision = planear(memoria, campanas, grupo, moneda, "live")
        imprime_plan(decision)
        print(f"  {aplicar(memoria, decision.lote)}")
    print(f"  MXN={total_grupo_estado(memoria, campanas, 'MX', 'MXN')}")
    print(f"  USD={total_grupo_estado(memoria, campanas, 'US', 'USD')}")
    print(f"  intentos={len(memoria.intentos)} conversion=ninguna")


def esc_datos_limites() -> None:
    casos = []
    ausente = par("D", "MXN")
    ausente[0] = replace(ausente[0], evidencia=None)
    casos.append(("ausente", ausente))
    inmaduro = par("I", "MXN")
    inmaduro[0] = replace(inmaduro[0], evidencia=replace(inmaduro[0].evidencia, madura=False))
    casos.append(("inmadura", inmaduro))
    sin_don = par("S", "MXN")
    sin_don[1] = replace(
        sin_don[1], evidencia=replace(sin_don[1].evidencia, utilizacion=D("0.95"), acos=D("0.20"))
    )
    casos.append(("sin_donante", sin_don))
    techo = par("T", "MXN")
    techo[0] = replace(techo[0], techo=D("100.05"))
    casos.append(("receptora_en_techo", techo))
    for nombre, campanas in casos:
        memoria = estado(campanas)
        decision = planear(memoria, campanas, campanas[0].grupo, "MXN", "live")
        print(f"  {nombre}: {decision.motivo} intentos={len(memoria.intentos)}")
    desconocido = par("N", "MXN")
    desconocido[1] = replace(desconocido[1], presupuesto=None)
    memoria = estado(desconocido)
    print(f"  total_desconocido: {planear(memoria, desconocido, 'N', 'MXN', 'live').motivo}")


def esc_invalidacion_antes() -> None:
    campanas = par("M", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "M", "MXN", "live")
    receptor = decision.lote.cambios[1].cid
    memoria.actual[receptor] = replace(
        memoria.actual[receptor], presupuesto=Dinero(D("144"), "MXN"), revision="humano-r2"
    )
    print(f"  {aplicar(memoria, decision.lote)}")
    fresco = estado(campanas)
    otra = planear(fresco, campanas, "M", "MXN", "live")
    print(f"  replan_sin_intentos={otra.motivo} permitido={otra.lote is not None}")


def esc_invalidacion_parcial() -> None:
    campanas = par("P", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "P", "MXN", "live")
    receptor = next(c.cid for c in decision.lote.cambios if c.delta > 0)
    print(
        f"  {aplicar(memoria, decision.lote, manual_en=receptor)} intentos={len(memoria.intentos)}"
    )
    print(f"  total_parcial={total_estado(memoria, 'MXN')}")
    mismo = planear(memoria, campanas, "P", "MXN", "live")
    nueva = planear(memoria, par("P", "MXN", "E2"), "P", "MXN", "live")
    print(f"  misma_evidencia={mismo.motivo} nueva_evidencia={nueva.motivo}")


def esc_shadow_live() -> None:
    campanas = par("L", "MXN")
    memoria = estado(campanas)
    shadow = planear(memoria, campanas, "L", "MXN", "shadow")
    print(f"  shadow_aplicar={aplicar(memoria, shadow.lote)}")
    live = planear(memoria, campanas, "L", "MXN", "live")
    print(f"  live_fresco={aplicar(memoria, live.lote)}")
    print(f"  shadow_viejo={aplicar(memoria, shadow.lote)}")
    print(f"  off={planear(memoria, campanas, 'L', 'MXN', 'off').motivo}")


def esc_replay() -> None:
    campanas = par("R", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "R", "MXN", "live")
    print(f"  primero={aplicar(memoria, decision.lote)}")
    print(f"  replay={aplicar(memoria, decision.lote)} acumulado={len(memoria.intentos)}")


def esc_dos_dias(politica: str) -> None:
    campanas = par("X", "MXN", "MISMA")
    memoria = estado(campanas)
    primero = planear(memoria, campanas, "X", "MXN", "live", politica)
    print(f"  dia1={aplicar(memoria, primero.lote)}")
    segundo = planear(memoria, list(memoria.actual.values()), "X", "MXN", "live", politica)
    print(f"  dia2={segundo.motivo} intentos_acumulados={len(memoria.intentos)}")
    if segundo.lote is not None:
        print(f"  dia2_aplicar={aplicar(memoria, segundo.lote)} acumulado={len(memoria.intentos)}")
    for cid in sorted(memoria.actual):
        print(f"  {cid}={memoria.actual[cid].presupuesto.texto()}")


def esc_timeout() -> None:
    campanas = par("W", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "W", "MXN", "live")
    receptor = next(c.cid for c in decision.lote.cambios if c.delta > 0)
    print(f"  receptor: {aplicar(memoria, decision.lote, fallo_en=receptor, fallo='timeout')}")
    print(f"  replay={aplicar(memoria, decision.lote)}")
    print(f"  reconcilia={reconciliar(memoria, decision.lote)}")
    print(f"  total={total_estado(memoria, 'MXN')} intentos={len(memoria.intentos)}")
    otra = estado(campanas)
    decision_don = planear(otra, campanas, "W", "MXN", "live")
    donante = next(c.cid for c in decision_don.lote.cambios if c.delta < 0)
    print(f"  donante: {aplicar(otra, decision_don.lote, fallo_en=donante, fallo='timeout')}")
    print(f"  reconcilia_donante={reconciliar(otra, decision_don.lote)}")
    print(f"  reanuda={aplicar(otra, decision_don.lote)} total={total_estado(otra, 'MXN')}")


def esc_rechazo_reversa() -> None:
    campanas = par("V", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "V", "MXN", "live")
    receptor = next(c.cid for c in decision.lote.cambios if c.delta > 0)
    print(f"  {aplicar(memoria, decision.lote, fallo_en=receptor, fallo='400')}")
    print(f"  total_parcial={total_estado(memoria, 'MXN')}")
    print(f"  reversa_parcial={revertir(memoria, decision.lote, 'david')}")
    print(f"  total_restaurado={total_estado(memoria, 'MXN')} intentos={len(memoria.intentos)}")
    abierto = decision.lote.lid in memoria.abiertos
    resultado = memoria.resultados[decision.lote.lid]
    print(f"  original_abierto={abierto} resultado={resultado}")


def esc_auth() -> None:
    for codigo in ("401", "403"):
        campanas = par(f"A{codigo}", "MXN")
        memoria = estado(campanas)
        decision = planear(memoria, campanas, f"A{codigo}", "MXN", "live")
        donante = next(c.cid for c in decision.lote.cambios if c.delta < 0)
        print(f"  {codigo}: {aplicar(memoria, decision.lote, fallo_en=donante, fallo=codigo)}")
        print(f"  replay={aplicar(memoria, decision.lote)} acumulado={len(memoria.intentos)}")


def esc_reversa_completa() -> None:
    campanas = par("Z", "MXN")
    memoria = estado(campanas)
    decision = planear(memoria, campanas, "Z", "MXN", "live")
    aplicar(memoria, decision.lote)
    print(f"  {revertir(memoria, decision.lote, 'david')}")
    print(f"  total={total_estado(memoria, 'MXN')} intentos={len(memoria.intentos)}")
    print(f"  orden_reversa={[cid for _lid, cid, _resultado in memoria.intentos[-2:]]}")


def esc_pacing() -> None:
    c = campana("PACE", "R", "MXN", "100.00", buena=True)
    ahora = dt.datetime(2026, 12, 13, 12, 0)
    gasto = GastoIntradia(Dinero(D("80"), "MXN"), ahora, DIA)
    decision = pacing(c, Dinero(D("100"), "MXN"), gasto, ahora)
    imprime_plan(decision)
    assert decision.lote
    reducida = replace(c, presupuesto=Dinero(D("80"), "MXN"), revision="pace-r2")
    print(f"  repite_misma_base={pacing(reducida, Dinero(D('100'), 'MXN'), gasto, ahora).motivo}")
    sin_gasto = pacing(c, Dinero(D("100"), "MXN"), GastoIntradia(None, None, DIA), ahora)
    print(f"  ausente={sin_gasto.motivo}")
    viejo = GastoIntradia(Dinero(D("80"), "MXN"), ahora - dt.timedelta(minutes=30), DIA)
    print(f"  stale={pacing(c, Dinero(D('100'), 'MXN'), viejo, ahora).motivo}")
    otro_dueno = pacing(replace(c, dueno="dayparting"), Dinero(D("100"), "MXN"), gasto, ahora)
    print(f"  dayparting={otro_dueno.motivo}")


def esc_total() -> None:
    campanas = par("Q", "MXN")
    memoria = estado(campanas)
    autorizacion = AutorizacionTotal(
        "david",
        "Q",
        "MXN",
        DIA,
        D("305.08"),
        {"Q-TOPE": D("110.05"), "Q-DON": D("195.03")},
    )
    decision = cambio_total(memoria, campanas, autorizacion)
    imprime_plan(decision)
    print(f"  {aplicar(memoria, decision.lote)}")
    vieja = replace(autorizacion, vence=DIA - dt.timedelta(days=1))
    print(f"  vencida={cambio_total(memoria, campanas, vieja).motivo}")


ESCENARIOS = {
    "mxn_usd": esc_mxn_usd,
    "datos_limites": esc_datos_limites,
    "invalidacion_antes": esc_invalidacion_antes,
    "invalidacion_parcial": esc_invalidacion_parcial,
    "shadow_live": esc_shadow_live,
    "replay": esc_replay,
    "timeout": esc_timeout,
    "rechazo_reversa": esc_rechazo_reversa,
    "auth": esc_auth,
    "reversa_completa": esc_reversa_completa,
    "pacing": esc_pacing,
    "cambio_total": esc_total,
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["all", *ESCENARIOS, "dos_dias"], default="all")
    parser.add_argument("--policy", choices=["safe", "naive"], default="safe")
    args = parser.parse_args()
    print(f"AUTO-05 prototipo desechable policy={args.policy} fecha={DIA}")
    if args.scenario == "dos_dias":
        print("\n=== dos_dias ===")
        esc_dos_dias(args.policy)
    else:
        for nombre, funcion in (
            ESCENARIOS.items()
            if args.scenario == "all"
            else [(args.scenario, ESCENARIOS[args.scenario])]
        ):
            print(f"\n=== {nombre} ===")
            funcion()
    print("\nFin: cero base, red, Amazon e imports de app.")


if __name__ == "__main__":
    main()
