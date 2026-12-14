"""Politica pura de redistribucion de presupuesto diario (AUTO-05, `presupuesto_v1`).

Sin IO, sin reloj, sin float ni conversion entre monedas: toda la aritmetica
corre en `Decimal` con moneda explicita y centavos (`ROUND_HALF_EVEN`).
Un solo par donante/receptora por grupo y evidencia; reducciones siempre
antes que aumentos; sin reparto proporcional ni pacing en esta entrega.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from operator import attrgetter
from types import MappingProxyType
from typing import Literal

from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.centavos import CENTAVO
from app.optimizer.temporada_config import CampanaTopada

VERSION_POLITICA = "presupuesto_v1"
DIAS_MADUREZ = 10
ESTADO_ACTIVA = "ENABLED"
DUENO_AUTO05 = "auto05"

Moneda = Literal["MXN", "USD"]
Plataforma = Literal["amazon_mx", "amazon_us"]
ModoPresupuesto = Literal["off", "shadow", "live"]
ModoOrigen = Literal["shadow", "live"]
TipoLote = Literal["redistribucion", "cambio_total", "pacing", "reversa"]
RolCambio = Literal["donante", "receptora"]
CampanaId = int | str
GrupoId = int | str

MONEDAS_VALIDAS: frozenset[str] = frozenset(PLATAFORMAS_MONEDA.values())
MODOS_PRESUPUESTO: tuple[str, ...] = ("off", "shadow", "live")

_CERO = Decimal("0.00")
_UNO = Decimal("1")
_NO_UTIL = Decimal("2")
_CERO_TD = dt.timedelta(0)
_VACIO_MAP: Mapping[CampanaId, str] = MappingProxyType({})
_GET_LINEA_EV = attrgetter("_linea_evidencia")
_SET = object.__setattr__


def _valida_decimal(valor: object, nombre: str) -> Decimal:
    if type(valor) is not Decimal:
        raise TypeError(f"{nombre} debe ser Decimal, llego {type(valor).__name__}")
    if not valor.is_finite():
        raise ValueError(f"{nombre} debe ser finito")
    return valor


def _valida_int(valor: object, nombre: str, *, minimo: int) -> int:
    if type(valor) is not int:
        raise TypeError(f"{nombre} debe ser int, llego {type(valor).__name__}")
    if valor < minimo:
        raise ValueError(f"{nombre} debe ser >= {minimo}")
    return valor


def _valida_id(valor: object, nombre: str) -> CampanaId:
    t = type(valor)
    if t is int:
        return valor  # type: ignore[return-value]
    if t is str and valor.strip():  # type: ignore[union-attr]
        return valor  # type: ignore[return-value]
    raise TypeError(f"{nombre} debe ser int o str no vacio, llego {valor!r}")


def _valida_fecha(valor: object, nombre: str) -> dt.date:
    if type(valor) is not dt.date:
        raise TypeError(f"{nombre} debe ser datetime.date, llego {type(valor).__name__}")
    return valor


def _valida_timestamp(valor: object, nombre: str) -> dt.datetime:
    if type(valor) is not dt.datetime:
        raise TypeError(f"{nombre} debe ser datetime.datetime, llego {type(valor).__name__}")
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise ValueError(f"{nombre} debe llevar zona horaria explicita")
    return valor


def _valida_dinero_pos(valor: object, nombre: str) -> Dinero:
    if type(valor) is not Dinero:
        raise TypeError(f"{nombre} debe ser Dinero")
    if valor.valor <= _CERO:
        raise ValueError(f"{nombre} debe ser positivo")
    return valor


def redondea_centavos(valor: Decimal) -> Decimal:
    """Cuantiza un Decimal finito a centavos con ROUND_HALF_EVEN."""
    return _valida_decimal(valor, "valor").quantize(CENTAVO, rounding=ROUND_HALF_EVEN)


def _dinero_exacto(valor: Decimal, moneda: Moneda) -> Dinero:
    inst = object.__new__(Dinero)
    _SET(inst, "valor", valor)
    _SET(inst, "moneda", moneda)
    return inst


@dataclass(frozen=True, slots=True)
class Dinero:
    """Monto exacto en centavos con moneda explicita; prohibe mezclar MXN y USD."""

    valor: Decimal
    moneda: Moneda

    def __post_init__(self) -> None:
        dec = _valida_decimal(self.valor, "valor")
        cuantizado = dec.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)
        if dec != cuantizado:
            raise ValueError(f"Dinero debe expresarse en centavos exactos, llego {dec}")
        if type(self.moneda) is not str or self.moneda not in MONEDAS_VALIDAS:
            raise ValueError(f"moneda invalida: {self.moneda!r}")
        _SET(self, "valor", cuantizado)

    def __add__(self, otro: Dinero) -> Dinero:
        if type(otro) is not Dinero:
            return NotImplemented
        if self.moneda != otro.moneda:
            raise ValueError(f"monedas distintas: {self.moneda} y {otro.moneda}")
        return _dinero_exacto(self.valor + otro.valor, self.moneda)

    def __sub__(self, otro: Dinero) -> Dinero:
        if type(otro) is not Dinero:
            return NotImplemented
        if self.moneda != otro.moneda:
            raise ValueError(f"monedas distintas: {self.moneda} y {otro.moneda}")
        return _dinero_exacto(self.valor - otro.valor, self.moneda)

    def texto(self) -> str:
        return f"{self.valor:.2f} {self.moneda}"


@dataclass(frozen=True, slots=True)
class CampanaBase:
    """Foto de configuracion vigente de una campana dentro de su grupo."""

    campana_id: CampanaId
    grupo_id: GrupoId
    plataforma: Plataforma
    presupuesto: Dinero | None
    config_observation_id: int | None
    config_observada_el: dt.datetime | None
    revision: str | None
    estado: str
    dueno_del_campo: str = DUENO_AUTO05

    def __post_init__(self) -> None:
        _valida_id(self.campana_id, "campana_id")
        _valida_id(self.grupo_id, "grupo_id")
        if type(self.plataforma) is not str or self.plataforma not in PLATAFORMAS_MONEDA:
            raise ValueError(f"plataforma invalida: {self.plataforma!r}")
        if self.presupuesto is not None:
            _valida_dinero_pos(self.presupuesto, "presupuesto")
        if self.config_observation_id is not None:
            _valida_int(self.config_observation_id, "config_observation_id", minimo=1)
        if self.config_observada_el is not None:
            _valida_timestamp(self.config_observada_el, "config_observada_el")
        if self.revision is not None and type(self.revision) is not str:
            raise TypeError("revision debe ser str o None")
        if type(self.estado) is not str or not self.estado.strip():
            raise ValueError("estado debe ser str no vacio")
        if type(self.dueno_del_campo) is not str or not self.dueno_del_campo.strip():
            raise ValueError("dueno_del_campo debe ser str no vacio")


def _acos_bajo_meta(ev: EvidenciaMadura) -> Decimal | None:
    target = ev.target_acos
    if target is None or target <= _CERO:
        return None
    gasto, venta = ev.gasto, ev.venta_atribuida
    if gasto is not None and venta is not None:
        return (
            None
            if venta.valor <= _CERO or gasto.valor > target * venta.valor
            else gasto.valor / venta.valor
        )
    if gasto is None and venta is None and ev.acos is not None and ev.acos <= target:
        return ev.acos
    return None


@dataclass(frozen=True, slots=True)
class EvidenciaMadura:
    """Metricas maduras de una campana en la ventana comun congelada."""

    campana_id: CampanaId
    moneda: Moneda
    ventana_inicio: dt.date
    ventana_fin: dt.date
    observed_at: dt.datetime
    evaluado_el: dt.datetime
    dias_topada: int | None
    utilizacion: Decimal | None
    gasto: Dinero | None
    venta_atribuida: Dinero | None
    pedidos: int | None
    acos: Decimal | None
    target_acos: Decimal | None
    ventana_utilizacion_dias: int | None = None
    dias_subutilizacion: int | None = None
    contenido_canonico: str = ""
    _firma_bytes: bytes = field(init=False, repr=False, compare=False)
    _acos_ok: Decimal | None = field(init=False, repr=False, compare=False)
    _madura: bool = field(init=False, repr=False, compare=False)
    _antig: dt.timedelta = field(init=False, repr=False, compare=False)
    _ventana: tuple[dt.date, dt.date, dt.datetime] = field(init=False, repr=False, compare=False)
    _d_top: int = field(init=False, repr=False, compare=False)
    _ped: int = field(init=False, repr=False, compare=False)
    _v_util: int = field(init=False, repr=False, compare=False)
    _d_sub: int = field(init=False, repr=False, compare=False)
    _util_cmp: Decimal = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _valida_id(self.campana_id, "campana_id")
        if type(self.moneda) is not str or self.moneda not in MONEDAS_VALIDAS:
            raise ValueError(f"moneda invalida: {self.moneda!r}")
        inicio = _valida_fecha(self.ventana_inicio, "ventana_inicio")
        fin = _valida_fecha(self.ventana_fin, "ventana_fin")
        if inicio > fin:
            raise ValueError("ventana_inicio posterior a ventana_fin")
        obs = _valida_timestamp(self.observed_at, "observed_at")
        eval_el = _valida_timestamp(self.evaluado_el, "evaluado_el")
        for c in ("dias_topada", "pedidos", "ventana_utilizacion_dias", "dias_subutilizacion"):
            if (v := getattr(self, c)) is not None:
                _valida_int(v, c, minimo=0)
        if (
            self.ventana_utilizacion_dias is not None
            and self.dias_subutilizacion is not None
            and self.dias_subutilizacion > self.ventana_utilizacion_dias
        ):
            raise ValueError("dias_subutilizacion supera ventana_utilizacion_dias")
        for c in ("utilizacion", "acos", "target_acos"):
            if (v := getattr(self, c)) is not None and _valida_decimal(v, c) < _CERO:
                raise ValueError(f"{c} debe ser Decimal >= 0 o None")
        for c in ("gasto", "venta_atribuida"):
            if (v := getattr(self, c)) is not None:
                if type(v) is not Dinero:
                    raise TypeError(f"{c} debe ser Dinero o None")
                if v.moneda != self.moneda or v.valor < _CERO:
                    raise ValueError(f"{c} debe ser >= 0 en {self.moneda}")
        if type(self.contenido_canonico) is not str:
            raise TypeError("contenido_canonico debe ser str")
        g_txt = "" if self.gasto is None else str(self.gasto.valor)
        v_txt = "" if self.venta_atribuida is None else str(self.venta_atribuida.valor)
        firma = (
            f"{self.moneda}|{inicio.toordinal()}|{fin.toordinal()}|"
            f"{self.dias_topada}|{self.ventana_utilizacion_dias}|{self.dias_subutilizacion}|"
            f"{self.utilizacion}|{g_txt}|{v_txt}|{self.pedidos}|"
            f"{self.acos}|{self.target_acos}|{self.contenido_canonico}\n"
        ).encode()
        _SET(self, "_firma_bytes", firma)
        _SET(self, "_acos_ok", _acos_bajo_meta(self))
        _SET(self, "_madura", (eval_el.astimezone(dt.UTC).date() - fin).days >= DIAS_MADUREZ)
        _SET(self, "_antig", eval_el - obs)
        _SET(self, "_ventana", (inicio, fin, eval_el))
        _SET(self, "_d_top", -1 if self.dias_topada is None else self.dias_topada)
        _SET(self, "_ped", -1 if self.pedidos is None else self.pedidos)
        v_u = self.ventana_utilizacion_dias
        _SET(self, "_v_util", -1 if v_u is None else v_u)
        _SET(self, "_d_sub", -1 if self.dias_subutilizacion is None else self.dias_subutilizacion)
        _SET(self, "_util_cmp", _NO_UTIL if self.utilizacion is None else self.utilizacion)


@dataclass(frozen=True, slots=True)
class CasoPresupuesto:
    """Insumo congelado de una campana: configuracion base y evidencia madura."""

    base: CampanaBase
    evidencia: EvidenciaMadura | None
    _linea_evidencia: bytes = field(init=False, repr=False, compare=False)
    _grupo_plat: tuple[GrupoId, Plataforma] = field(init=False, repr=False, compare=False)
    _llave_grupo: tuple[GrupoId, Plataforma, tuple[dt.date, dt.date, dt.datetime] | None] = field(
        init=False, repr=False, compare=False
    )
    _elegible_base: bool = field(init=False, repr=False, compare=False)
    _presup_val: Decimal = field(init=False, repr=False, compare=False)
    _cid: CampanaId = field(init=False, repr=False, compare=False)
    _cfg_at: dt.datetime | None = field(init=False, repr=False, compare=False)
    _obs_con_ev: dt.datetime | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.base) is not CampanaBase:
            raise TypeError("base debe ser CampanaBase")
        b, ev = self.base, self.evidencia
        if ev is not None:
            if type(ev) is not EvidenciaMadura:
                raise TypeError("evidencia debe ser EvidenciaMadura o None")
            if ev.campana_id != b.campana_id:
                raise ValueError("campana_id distinto entre base y evidencia")
        mon_plat = PLATAFORMAS_MONEDA[b.plataforma]
        mon_ok = (b.presupuesto is None or b.presupuesto.moneda == mon_plat) and (
            ev is None or ev.moneda == mon_plat
        )
        cfg_at = b.config_observada_el
        eleg_base = (
            b.estado == ESTADO_ACTIVA
            and mon_ok
            and b.presupuesto is not None
            and b.config_observation_id is not None
            and cfg_at is not None
            and bool(b.revision)
            and b.dueno_del_campo == DUENO_AUTO05
            and ev is not None
            and ev._madura
            and ev._antig >= _CERO_TD
        )
        pref = f"{b.campana_id}|{b.estado}|{b.dueno_del_campo}|".encode()
        obs_min = (
            cfg_at
            if (cfg_at is None or ev is None)
            else (cfg_at if cfg_at <= ev.observed_at else ev.observed_at)
        )
        _SET(self, "_linea_evidencia", pref + (b"NONE\n" if ev is None else ev._firma_bytes))
        _SET(self, "_grupo_plat", (b.grupo_id, b.plataforma))
        _SET(self, "_llave_grupo", (b.grupo_id, b.plataforma, None if ev is None else ev._ventana))
        _SET(self, "_elegible_base", eleg_base)
        _SET(self, "_presup_val", _CERO if b.presupuesto is None else b.presupuesto.valor)
        _SET(self, "_cid", b.campana_id)
        _SET(self, "_cfg_at", cfg_at)
        _SET(self, "_obs_con_ev", obs_min)


@dataclass(frozen=True, slots=True)
class CambioPresupuesto:
    """Decision de presupuesto para una campana con ventana y observacion congeladas."""

    campana_id: CampanaId
    rol: RolCambio
    antes: Dinero
    despues: Dinero
    config_observation_id: int
    revision_base: str
    window_start: dt.date
    window_end: dt.date
    data_observed_at: dt.datetime

    def __post_init__(self) -> None:
        _valida_id(self.campana_id, "campana_id")
        if self.rol not in ("donante", "receptora"):
            raise ValueError(f"rol invalido: {self.rol!r}")
        _valida_dinero_pos(self.antes, "antes")
        _valida_dinero_pos(self.despues, "despues")
        if self.antes.moneda != self.despues.moneda:
            raise ValueError("antes y despues deben compartir moneda")
        if (self.rol == "donante" and self.despues.valor >= self.antes.valor) or (
            self.rol == "receptora" and self.despues.valor <= self.antes.valor
        ):
            raise ValueError(f"direccion incompatible con rol {self.rol}")
        _valida_int(self.config_observation_id, "config_observation_id", minimo=1)
        if type(self.revision_base) is not str or not self.revision_base:
            raise ValueError("revision_base debe ser str no vacio")
        if _valida_fecha(self.window_start, "window_start") > _valida_fecha(
            self.window_end, "window_end"
        ):
            raise ValueError("window_start posterior a window_end")
        _valida_timestamp(self.data_observed_at, "data_observed_at")

    @property
    def delta(self) -> Decimal:
        return self.despues.valor - self.antes.valor


@dataclass(frozen=True, slots=True)
class LotePresupuesto:
    """Lote inmutable de redistribucion con casos, cambios y ventanas congeladas."""

    huella: str
    tipo: TipoLote
    grupo_id: GrupoId
    plataforma: Plataforma
    moneda: Moneda
    modo_origen: ModoOrigen
    liberado_live: bool
    evidencia_sha256: str
    cambios: tuple[CambioPresupuesto, ...]
    total_antes: Dinero
    total_despues: Dinero
    casos: tuple[CasoPresupuesto, ...]
    window_start: dt.date
    window_end: dt.date
    data_observed_at: dt.datetime
    autorizacion_total_id: int | None = None

    def __post_init__(self) -> None:
        if self.modo_origen not in ("shadow", "live"):
            raise ValueError(f"modo_origen invalido: {self.modo_origen!r}")
        if self.liberado_live != (self.modo_origen == "live"):
            raise ValueError("liberado_live debe coincidir con modo_origen == 'live'")
        if self.total_antes.moneda != self.moneda or self.total_despues.moneda != self.moneda:
            raise ValueError("totales del lote deben usar la moneda del lote")
        if not self.cambios:
            raise ValueError("un lote debe tener al menos un cambio")
        if self.tipo == "redistribucion":
            if self.autorizacion_total_id is not None or self.total_antes != self.total_despues:
                raise ValueError("redistribucion invalida")
            suma = _CERO
            for c in self.cambios:
                suma += c.delta
            if suma != _CERO:
                raise ValueError("la suma de deltas en redistribucion debe ser cero")


@dataclass(frozen=True, slots=True)
class Abstencion:
    """Resultado explicito cuando la politica no emite lote."""

    motivo: str
    grupo_id: GrupoId | None = None
    moneda: Moneda | None = None
    evidencia_sha256: str | None = None
    window_start: dt.date | None = None
    window_end: dt.date | None = None
    data_observed_at: dt.datetime | None = None
    motivos_por_campana: Mapping[CampanaId, str] = field(default_factory=lambda: _VACIO_MAP)

    def __post_init__(self) -> None:
        if type(self.motivo) is not str or not self.motivo.strip():
            raise ValueError("motivo de abstencion debe ser str no vacio")
        if type(self.motivos_por_campana) is not MappingProxyType:
            _SET(self, "motivos_por_campana", MappingProxyType(dict(self.motivos_por_campana)))


@dataclass(frozen=True, slots=True)
class PoliticaPresupuesto:
    """Parametros explicitos de la politica. Sin defaults live; valida tipos."""

    topada: CampanaTopada
    min_pedidos_maduros: int
    max_antiguedad_evidencia: dt.timedelta
    ventana_utilizacion_dias: int
    dias_subutilizacion_min: int
    max_utilizacion_donante: Decimal
    max_cambio_pct: Decimal
    max_cambio_abs_por_moneda: Mapping[Moneda, Dinero]
    piso_y_techo_por_campana: Mapping[CampanaId, tuple[Dinero, Dinero]]
    max_movimiento_grupo: Dinero
    max_total_grupo: Dinero
    _rangos: dict[CampanaId, tuple[Decimal, Decimal, Moneda]] = field(
        init=False, repr=False, compare=False
    )
    _cambio_abs: dict[Moneda, Decimal] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.topada) is not CampanaTopada:
            raise TypeError("topada debe ser CampanaTopada")
        if not (_CERO < _valida_decimal(self.topada.pct, "topada.pct") <= _UNO):
            raise ValueError("topada.pct debe estar en (0, 1]")
        _valida_int(self.topada.dias, "topada.dias", minimo=1)
        _valida_int(self.min_pedidos_maduros, "min_pedidos_maduros", minimo=1)
        if type(self.max_antiguedad_evidencia) is not dt.timedelta:
            raise TypeError("max_antiguedad_evidencia debe ser timedelta")
        if self.max_antiguedad_evidencia <= _CERO_TD:
            raise ValueError("max_antiguedad_evidencia debe ser > 0")
        _valida_int(self.ventana_utilizacion_dias, "ventana_utilizacion_dias", minimo=1)
        d_sub = _valida_int(self.dias_subutilizacion_min, "dias_subutilizacion_min", minimo=1)
        if d_sub > self.ventana_utilizacion_dias:
            raise ValueError("dias_subutilizacion_min supera ventana_utilizacion_dias")
        if not (_CERO <= _valida_decimal(self.max_utilizacion_donante, "max_utilizacion") < _UNO):
            raise ValueError("max_utilizacion_donante debe estar en [0, 1)")
        if not (_CERO < _valida_decimal(self.max_cambio_pct, "max_cambio_pct") <= _UNO):
            raise ValueError("max_cambio_pct debe estar en (0, 1]")
        self._valida_limites()

    def _valida_limites(self) -> None:
        if not isinstance(self.max_cambio_abs_por_moneda, Mapping) or not (
            self.max_cambio_abs_por_moneda
        ):
            raise ValueError("max_cambio_abs_por_moneda debe ser un mapeo no vacio")
        c_limpios: dict[Moneda, Dinero] = {}
        c_val: dict[Moneda, Decimal] = {}
        for mon, monto in self.max_cambio_abs_por_moneda.items():
            if type(mon) is not str or mon not in MONEDAS_VALIDAS:
                raise ValueError(f"moneda invalida: {mon!r}")
            din = _valida_dinero_pos(monto, "max_cambio_abs_por_moneda")
            if din.moneda != mon:
                raise ValueError("moneda del Dinero no coincide con la clave")
            c_limpios[mon], c_val[mon] = din, din.valor  # type: ignore[index]
        _SET(self, "_cambio_abs", c_val)
        _SET(self, "max_cambio_abs_por_moneda", MappingProxyType(c_limpios))

        if not isinstance(self.piso_y_techo_por_campana, Mapping):
            raise TypeError("piso_y_techo_por_campana debe ser Mapping")
        r_limpios: dict[CampanaId, tuple[Dinero, Dinero]] = {}
        r_val: dict[CampanaId, tuple[Decimal, Decimal, Moneda]] = {}
        for cid, par in self.piso_y_techo_por_campana.items():
            _valida_id(cid, "campana_id")
            if type(par) is not tuple or len(par) != 2:
                raise TypeError("piso_y_techo_por_campana requiere (Dinero, Dinero)")
            piso, techo = par
            if type(piso) is not Dinero or type(techo) is not Dinero:
                raise TypeError("piso y techo deben ser Dinero")
            if piso.moneda != techo.moneda or piso.valor < _CERO or techo.valor <= _CERO:
                raise ValueError("piso y techo invalidos")
            if piso.valor > techo.valor:
                raise ValueError("piso no puede superar techo")
            r_limpios[cid] = (piso, techo)
            r_val[cid] = (piso.valor, techo.valor, piso.moneda)
        _SET(self, "_rangos", r_val)
        _SET(self, "piso_y_techo_por_campana", MappingProxyType(r_limpios))

        mov = _valida_dinero_pos(self.max_movimiento_grupo, "max_movimiento_grupo")
        tot = _valida_dinero_pos(self.max_total_grupo, "max_total_grupo")
        if mov.moneda != tot.moneda:
            raise ValueError("max_movimiento_grupo y max_total_grupo deben compartir moneda")


def _clave_id(cid: CampanaId) -> tuple[int, int | str]:
    return (0, cid) if type(cid) is int else (1, cid)


def _ordena_sin_duplicados(casos: list[CasoPresupuesto]) -> tuple[CasoPresupuesto, ...]:
    n = len(casos)
    if n <= 1:
        return tuple(casos)
    t0 = type(casos[0]._cid)
    mismo = all(type(c._cid) is t0 for c in casos)
    ord_c = (
        sorted(casos, key=attrgetter("_cid"))
        if mismo
        else sorted(casos, key=lambda c: _clave_id(c._cid))
    )
    for i in range(1, n):
        if ord_c[i]._cid == ord_c[i - 1]._cid:
            raise ValueError(f"campana_id duplicado en casos: {ord_c[i]._cid!r}")
    return tuple(ord_c)


def _normaliza_activas(
    casos: tuple[CasoPresupuesto, ...], *, en_orden: bool, todas_activas: bool
) -> tuple[CasoPresupuesto, ...]:
    if todas_activas:
        return casos if en_orden else _ordena_sin_duplicados(list(casos))
    activas = [c for c in casos if c.base.estado == ESTADO_ACTIVA]
    if not activas:
        return ()
    if not en_orden:
        _ordena_sin_duplicados(list(casos))
        return _ordena_sin_duplicados(activas)
    return tuple(activas)


def _evidencia_sha256(
    activas: tuple[CasoPresupuesto, ...],
    grupo_id: GrupoId,
    plataforma: Plataforma,
    moneda: Moneda,
    topada: CampanaTopada,
) -> str:
    enc = f"{VERSION_POLITICA}|{grupo_id}|{plataforma}|{moneda}|{topada.pct}|{topada.dias}\n"
    h = hashlib.sha256(enc.encode())
    h.update(b"".join(map(_GET_LINEA_EV, activas)))
    return h.hexdigest()


def _elige_mejor(
    cands: list[CasoPresupuesto],
    politica: PoliticaPresupuesto,
    moneda: Moneda,
    tope_mov: Decimal,
    mismo_tipo: bool,
    motivos: dict[CampanaId, str],
    *,
    es_receptora: bool,
) -> tuple[CasoPresupuesto | None, Decimal, bool, bool]:
    rangos = politica._rangos
    pct_cambio = politica.max_cambio_pct
    mejor: CasoPresupuesto | None = None
    mejor_m: Decimal | None = None
    mejor_d = 0
    mejor_id: object = None
    mejor_cap = _CERO
    falta_lim = mon_mala = False
    for caso in cands:
        cid = caso._cid
        lim = rangos.get(cid)
        if lim is None:
            falta_lim = True
            motivos[cid] = "limites_incompletos"
            continue
        piso_v, techo_v, lim_mon = lim
        if lim_mon != moneda:
            mon_mala = True
            continue
        ev = caso.evidencia
        metrica = ev._acos_ok if es_receptora else ev._util_cmp  # type: ignore[union-attr]
        dias = ev._d_top if es_receptora else ev._d_sub  # type: ignore[union-attr]
        cid_k = cid if mismo_tipo else _clave_id(cid)
        if mejor_m is not None:
            if metrica > mejor_m:  # type: ignore[operator]
                continue
            if metrica == mejor_m and (dias < mejor_d or (dias == mejor_d and cid_k >= mejor_id)):
                continue
        presup = caso._presup_val
        espacio = (techo_v - presup) if es_receptora else (presup - piso_v)
        if espacio <= _CERO:
            motivos[cid] = "limites_sin_capacidad"
            continue
        cap = min(
            (presup * pct_cambio).quantize(CENTAVO, rounding=ROUND_HALF_EVEN), espacio, tope_mov
        )
        if cap > _CERO:
            mejor, mejor_m, mejor_d, mejor_id, mejor_cap = caso, metrica, dias, cid_k, cap
    return mejor, mejor_cap, falta_lim, mon_mala


def _procesa_general(
    caso: CasoPresupuesto,
    politica: PoliticaPresupuesto,
    grupo_id: GrupoId,
    moneda: Moneda,
    ventana: tuple[dt.date, dt.date, dt.datetime] | None,
    err_ventana: str | None,
    data_obs: dt.datetime | None,
    max_cfg_at: dt.datetime | None,
    recs: list[CasoPresupuesto],
    dons: list[CasoPresupuesto],
    motivos: dict[CampanaId, str],
) -> tuple | Abstencion:
    b, ev = caso.base, caso.evidencia
    if (b.presupuesto is not None and b.presupuesto.moneda != moneda) or (
        ev is not None and ev.moneda != moneda
    ):
        return Abstencion("grupo_o_moneda_mezclado", grupo_id, moneda)
    if b.estado != ESTADO_ACTIVA:
        return False, _CERO, ventana, err_ventana, data_obs, max_cfg_at
    cfg_at = b.config_observada_el
    if b.presupuesto is None or b.config_observation_id is None or cfg_at is None or not b.revision:
        return Abstencion("total_desconocido", grupo_id, moneda)
    if max_cfg_at is None or cfg_at > max_cfg_at:
        max_cfg_at = cfg_at
    if ev is not None:
        if ventana is None:
            ventana = ev._ventana
        elif ev._ventana != ventana:
            err_ventana = "ventana_no_comun"
    obs_uso = cfg_at
    if b.dueno_del_campo != DUENO_AUTO05:
        motivos[caso._cid] = "otro_dueno"
    elif ev is None:
        motivos[caso._cid] = "sin_evidencia"
    elif not ev._madura:
        motivos[caso._cid] = "evidencia_inmadura"
    elif ev._antig < _CERO_TD or ev._antig > politica.max_antiguedad_evidencia:
        motivos[caso._cid] = "evidencia_stale"
    else:
        obs_uso = caso._obs_con_ev  # type: ignore[assignment]
        if (
            ev._d_top >= politica.topada.dias
            and ev._ped >= politica.min_pedidos_maduros
            and ev._acos_ok is not None
        ):
            recs.append(caso)
        elif (
            ev._util_cmp <= politica.max_utilizacion_donante
            and ev._v_util >= politica.ventana_utilizacion_dias
            and ev._d_sub >= politica.dias_subutilizacion_min
        ):
            dons.append(caso)
    if data_obs is None or obs_uso < data_obs:
        data_obs = obs_uso
    return True, caso._presup_val, ventana, err_ventana, data_obs, max_cfg_at


def _recorre_grupo(
    casos: tuple[CasoPresupuesto, ...], politica: PoliticaPresupuesto
) -> tuple | Abstencion:
    """Recorre `casos` una sola vez validando grupo, ventana, total y candidatas."""
    c0 = casos[0]
    grupo_plat = c0._grupo_plat
    grupo_id, plataforma = grupo_plat
    moneda: Moneda = PLATAFORMAS_MONEDA[plataforma]  # type: ignore[assignment]
    if (
        politica.max_movimiento_grupo.moneda != moneda
        or politica.max_total_grupo.moneda != moneda
        or moneda not in politica._cambio_abs
    ):
        return Abstencion("grupo_o_moneda_mezclado", grupo_id, moneda)

    top_dias = politica.topada.dias
    min_ped = politica.min_pedidos_maduros
    max_antig = politica.max_antiguedad_evidencia
    vent_util = politica.ventana_utilizacion_dias
    sub_min = politica.dias_subutilizacion_min
    max_util = politica.max_utilizacion_donante

    recs: list[CasoPresupuesto] = []
    dons: list[CasoPresupuesto] = []
    motivos: dict[CampanaId, str] = {}
    total_val = _CERO
    en_orden = todas_activas = True
    prev_id: CampanaId | None = None
    tipo0 = type(c0._cid)
    ventana = c0.evidencia._ventana if c0._elegible_base and c0.evidencia is not None else None
    llave0 = c0._llave_grupo if c0._elegible_base else None
    err_ventana: str | None = None
    data_obs: dt.datetime | None = c0._cfg_at if c0._elegible_base else None
    max_cfg_at: dt.datetime | None = data_obs

    for caso in casos:
        cid = caso._cid
        if prev_id is not None and (type(cid) is not tipo0 or cid <= prev_id):  # type: ignore[operator]
            en_orden = False
        prev_id = cid
        if caso._elegible_base and caso._llave_grupo == llave0:
            total_val += caso._presup_val
            cfg_at = caso._cfg_at
            ev = caso.evidencia
            if cfg_at > max_cfg_at:  # type: ignore[operator]
                max_cfg_at = cfg_at
            if ev._antig > max_antig:  # type: ignore[union-attr]
                motivos[cid] = "evidencia_stale"
                obs_uso = cfg_at
            else:
                obs_uso = caso._obs_con_ev
                if ev._d_top >= top_dias and ev._ped >= min_ped and ev._acos_ok is not None:  # type: ignore[union-attr]
                    recs.append(caso)
                elif ev._util_cmp <= max_util and ev._v_util >= vent_util and ev._d_sub >= sub_min:  # type: ignore[union-attr]
                    dons.append(caso)
            if obs_uso < data_obs:  # type: ignore[operator]
                data_obs = obs_uso
            continue

        if caso._grupo_plat != grupo_plat:
            return Abstencion("grupo_o_moneda_mezclado", grupo_id, moneda)
        paso = _procesa_general(
            caso,
            politica,
            grupo_id,
            moneda,
            ventana,
            err_ventana,
            data_obs,
            max_cfg_at,
            recs,
            dons,
            motivos,
        )
        if type(paso) is Abstencion:
            return paso
        es_act, p_val, ventana, err_ventana, data_obs, max_cfg_at = paso
        if es_act:
            total_val += p_val
        else:
            todas_activas = False

    ordenadas = _normaliza_activas(casos, en_orden=en_orden, todas_activas=todas_activas)
    if not ordenadas:
        return Abstencion("grupo_vacio", grupo_id, moneda)
    if err_ventana is None:
        if ventana is None:
            err_ventana = "sin_evidencia"
        elif max_cfg_at is not None and max_cfg_at > ventana[2]:
            err_ventana = "ventana_no_comun"
    return (
        grupo_id,
        plataforma,
        moneda,
        ordenadas,
        total_val,
        ventana,
        err_ventana,
        data_obs,
        recs,
        dons,
        motivos,
    )


def decide_redistribucion(
    casos: tuple[CasoPresupuesto, ...],
    politica: PoliticaPresupuesto,
    *,
    modo: str,
    evidencia_consumida: bool,
    lote_abierto: bool,
) -> LotePresupuesto | Abstencion:
    """Propone a lo sumo un par donante/receptora conservando el total al centavo."""
    if type(politica) is not PoliticaPresupuesto:
        raise TypeError("politica debe ser PoliticaPresupuesto")
    if type(modo) is not str or modo not in MODOS_PRESUPUESTO:
        raise ValueError(f"modo fuera de {MODOS_PRESUPUESTO}: {modo!r}")
    if type(evidencia_consumida) is not bool or type(lote_abierto) is not bool:
        raise TypeError("evidencia_consumida y lote_abierto deben ser bool")
    if modo == "off":
        return Abstencion("off_sin_lote")
    if not casos:
        return Abstencion("grupo_vacio")

    res = _recorre_grupo(casos, politica)
    if type(res) is Abstencion:
        return res
    g_id, plat, mon, activas, tot_val, vent, err_vent, data_obs, recs, dons, mot = res
    ev_sha = _evidencia_sha256(activas, g_id, plat, mon, politica.topada)
    if lote_abierto:
        return Abstencion("lote_abierto_requiere_reconciliacion", g_id, mon, ev_sha)
    if evidencia_consumida:
        return Abstencion("evidencia_ya_consumida", g_id, mon, ev_sha)
    if err_vent is not None or vent is None:
        return Abstencion(err_vent or "sin_evidencia", g_id, mon, ev_sha)
    w_start, w_end, _ = vent
    if not recs or not dons:
        m = "sin_receptora" if not recs else "sin_donante"
        return Abstencion(m, g_id, mon, ev_sha, w_start, w_end, None, mot)

    tope = min(politica._cambio_abs[mon], politica.max_movimiento_grupo.valor)
    mismo_t = type(activas[0]._cid) is type(activas[-1]._cid)
    rec, sub, falta_r, mon_r = _elige_mejor(
        recs, politica, mon, tope, mismo_t, mot, es_receptora=True
    )
    don, baj, falta_d, mon_d = _elige_mejor(
        dons, politica, mon, tope, mismo_t, mot, es_receptora=False
    )
    if mon_r or mon_d or falta_r or falta_d or rec is None or don is None:
        m_lim = (
            "grupo_o_moneda_mezclado"
            if (mon_r or mon_d)
            else ("limites_incompletos" if (falta_r or falta_d) else "limites_sin_capacidad")
        )
        return Abstencion(m_lim, g_id, mon, ev_sha, w_start, w_end, None, mot)

    assert data_obs is not None
    total_antes = _dinero_exacto(tot_val, mon)
    if total_antes.valor > politica.max_total_grupo.valor:
        return Abstencion("total_actual_sobre_limite", g_id, mon, ev_sha, w_start, w_end, data_obs)

    delta_d = _dinero_exacto(sub if sub < baj else baj, mon)
    db, rb = don.base, rec.base
    assert db.presupuesto is not None and rb.presupuesto is not None
    assert db.config_observation_id is not None and db.revision is not None
    assert rb.config_observation_id is not None and rb.revision is not None
    c0 = CambioPresupuesto(
        db.campana_id,
        "donante",
        db.presupuesto,
        db.presupuesto - delta_d,
        db.config_observation_id,
        db.revision,
        w_start,
        w_end,
        data_obs,
    )
    c1 = CambioPresupuesto(
        rb.campana_id,
        "receptora",
        rb.presupuesto,
        rb.presupuesto + delta_d,
        rb.config_observation_id,
        rb.revision,
        w_start,
        w_end,
        data_obs,
    )
    modo_origen: ModoOrigen = "live" if modo == "live" else "shadow"
    crudo = (
        f"redistribucion|{g_id}|{plat}|{mon}|{modo_origen}|"
        f"{ev_sha}|{w_start.toordinal()}|{w_end.toordinal()}\n"
        f"{c0.campana_id}|donante|{c0.antes.valor}|{c0.despues.valor}|"
        f"{c0.config_observation_id}|{c0.revision_base}\n"
        f"{c1.campana_id}|receptora|{c1.antes.valor}|{c1.despues.valor}|"
        f"{c1.config_observation_id}|{c1.revision_base}\n"
    )
    huella = hashlib.sha256(crudo.encode()).hexdigest()
    return LotePresupuesto(
        huella,
        "redistribucion",
        g_id,
        plat,
        mon,
        modo_origen,
        modo_origen == "live",
        ev_sha,
        (c0, c1),
        total_antes,
        total_antes,
        activas,
        w_start,
        w_end,
        data_obs,
    )
