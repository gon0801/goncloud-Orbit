"""Presentacion de /campanas. No calcula metricas: clasifica y suma filas.

Las filas ya vienen de `dash.campanas` y de `filtra_y_ordena_campanas`.
Aqui solo se decide el estado visual, las tarjetas por plataforma y los
grupos de la lista. Una suma con un None queda en None (no se publica un
parcial) y cada plataforma conserva su moneda.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.dashboard_resumen import CANALES, acos_texto
from app.etiquetas import etiqueta as etiqueta_de
from app.optimizer.goals import PELDANOS_CASCADA

# Grupos de la lista, en el orden aprobado. Los tres primeros abren por
# defecto: son los que piden atencion. Un grupo vacio no se pinta.
GRUPOS_ESTADO = (
    ("gasto", "Gasto sin venta", True),
    ("sobre", "Sobre la meta", True),
    ("sint", "Sin meta", True),
    ("en", "En meta", False),
    ("inactiva", "Sin actividad", False),
)

VISTAS_RAPIDAS = frozenset({clave for clave, _etiqueta, _abierto in GRUPOS_ESTADO} | {"todas"})

# Orden de las vistas rapidas en pantalla: «Todas» y luego los cinco grupos.
VISTAS_RAPIDAS_ORDEN = (("todas", "Todas"),) + tuple(
    (clave, etiqueta) for clave, etiqueta, _abierto in GRUPOS_ESTADO
)

# Columnas que YA estan en la pantalla. No se inventan orders/impressions.
COLUMNAS_ORDEN = (
    "nombre",
    "estado",
    "plataforma",
    "cost",
    "revenue",
    "clicks",
    "acos",
    "target",
    "procedencia",
)
COLUMNAS_NUMERICAS = frozenset({"cost", "revenue", "clicks", "acos", "target"})
COLUMNAS_TEXTO = {
    "nombre": "Campaña",
    "estado": "Estado",
    "plataforma": "Plataforma",
    "cost": "Gasto",
    "revenue": "Ventas",
    "clicks": "Clics",
    "acos": "ACoS",
    "target": "Meta de ACoS",
    "procedencia": "De dónde sale la meta",
}
ESTADOS_CAMPANA = ("ENABLED", "PAUSED", "ARCHIVED")

_BARRA = (
    ("en", "En meta"),
    ("sobre", "Sobre la meta"),
    ("gasto", "Gasto sin venta"),
    ("sint", "Sin meta"),
    ("inactiva", "Sin actividad"),
)
_ORDEN_PLATAFORMA = ("amazon_mx", "amazon_us", "meli")


def _num(valor) -> Decimal | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None


def _suma(valores: list[Decimal | None]) -> Decimal | None:
    if not valores or any(valor is None for valor in valores):
        return None
    return sum(valores, Decimal(0))


def _texto_dinero(total: Decimal | None) -> str:
    if total is None:
        return "—"
    return f"${total:,.2f}"


def _texto_clicks(total: Decimal | None) -> str:
    if total is None:
        return "—"
    if total == total.to_integral_value():
        return f"{int(total):,}"
    return f"{total:,.2f}"


def _texto_pct(valor) -> str | None:
    numero = _num(valor)
    if numero is None:
        return None
    return f"{numero:,.2f} %"


def _dos_decimales(valor) -> str:
    numero = _num(valor)
    if numero is None:
        return str(valor)
    return f"{numero:,.2f}"


@dataclass(frozen=True)
class EstadoFila:
    clave: str
    etiqueta: str


def _target_valor(item: dict) -> str | None:
    target = item.get("target_efectivo")
    if not isinstance(target, dict):
        return None
    valor = target.get("valor")
    if valor is None:
        return None
    return str(valor)


def estado_de(item: dict) -> EstadoFila | None:
    """Orden del diseno: inactiva, gasto sin venta, sin meta, sobre, en.

    Un rango o «mixto» no es una meta unica: no se compara y no se llama
    «sin meta». Cost o revenue desconocidos no se tratan como cero.
    """
    metricas = item.get("metricas_30d") or {}
    cost = _num(metricas.get("cost"))
    revenue = _num(metricas.get("ad_revenue"))
    if cost is not None and cost == 0:
        return EstadoFila("inactiva", "Sin actividad")
    if cost is not None and cost > 0 and revenue is not None and revenue == 0:
        return EstadoFila("gasto", "Gasto sin venta")
    valor = _target_valor(item)
    target = _num(valor) if valor is not None else None
    if cost is not None and cost > 0 and valor is None:
        return EstadoFila("sint", "Sin meta")
    acos = _num(metricas.get("acos"))
    if target is None or acos is None:
        # Sin una meta unica contra la que comparar (rango, mixto o dato
        # incompleto) la fila sigue visible en «Sin meta»: no se inventa 0
        # ni se pierde una campana con dinero en juego.
        return EstadoFila("sint", "Sin meta")
    if acos > target:
        diff = (acos - target).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return EstadoFila("sobre", f"+{diff} puntos sobre la meta")
    return EstadoFila("en", "En meta")


@dataclass(frozen=True)
class FilaVista:
    item: dict
    estado: EstadoFila | None

    @property
    def clase(self) -> str:
        if self.estado is None:
            return ""
        return f"fila-{self.estado.clave}"

    @property
    def plataforma(self) -> str:
        return str(self.item.get("plataforma") or "")

    @property
    def plataforma_etiqueta(self) -> str:
        return etiqueta_de(self.plataforma, "plataforma")

    @property
    def moneda(self) -> str:
        return str(self.item.get("moneda") or "—")

    @property
    def estado_texto(self) -> str | None:
        status = self.item.get("status")
        if not status:
            return None
        return etiqueta_de(str(status), "estado_campana").lower()

    @property
    def meta_texto(self) -> str:
        target = self.item.get("target_efectivo")
        if not isinstance(target, dict) or target.get("valor") is None:
            return "sin meta"
        valor = str(target.get("valor"))
        pct = _texto_pct(valor)
        texto = f"meta {pct if pct is not None else f'{valor} %'}"
        peldano = target.get("peldano")
        if peldano:
            texto += f" ({etiqueta_de(str(peldano), 'procedencia').lower()})"
        return texto

    @property
    def cost_txt(self) -> str:
        return _texto_dinero(_num((self.item.get("metricas_30d") or {}).get("cost")))

    @property
    def revenue_txt(self) -> str:
        return _texto_dinero(_num((self.item.get("metricas_30d") or {}).get("ad_revenue")))

    @property
    def clicks_txt(self) -> str:
        return _texto_clicks(_num((self.item.get("metricas_30d") or {}).get("clicks")))

    @property
    def acos_txt(self) -> str:
        metricas = self.item.get("metricas_30d") or {}
        if metricas.get("sin_ventas"):
            return "sin ventas"
        return _texto_pct(metricas.get("acos")) or "—"

    @property
    def meta_valor_txt(self) -> str:
        """Valor de la meta para la columna propia; un hueco se pinta «—»."""
        target = self.item.get("target_efectivo")
        if not isinstance(target, dict) or target.get("valor") is None:
            return "—"
        valor = str(target.get("valor"))
        pct = _texto_pct(valor)
        if pct is not None:
            return pct
        # Un rango o «mixto» no es un numero unico: se conserva tal cual.
        return valor if valor.rstrip().endswith("%") else f"{valor} %"

    @property
    def diagnostico(self) -> str:
        """Etiqueta semantica de la fila. El color vive en el chip, no en el importe."""
        if self.estado is None:
            return ""
        if self.estado.clave == "gasto":
            return "sin ventas"
        return self.estado.etiqueta

    @property
    def diagnostico_tono(self) -> str:
        if self.estado is None:
            return "neutro"
        return {
            "gasto": "alerta",
            "sobre": "aviso",
            "en": "ok",
        }.get(self.estado.clave, "neutro")

    @property
    def subtitulo(self) -> str:
        partes = [self.plataforma_etiqueta, self.moneda]
        if self.estado_texto:
            partes.append(self.estado_texto)
        partes.append(self.meta_texto)
        return " · ".join(partes)

    @property
    def movil_valor(self) -> str:
        if self.estado is not None and self.estado.clave in ("gasto", "inactiva"):
            return self.cost_txt
        return self.acos_txt

    @property
    def movil_etiqueta(self) -> str:
        if self.estado is not None and self.estado.clave == "gasto":
            return "gastado"
        if self.estado is not None and self.estado.clave == "sobre":
            return self.estado.etiqueta
        return ""

    @property
    def movil_linea(self) -> str:
        if self.estado is not None and self.estado.clave == "gasto":
            clics = self.clicks_txt
            plural = "clic" if clics == "1" else "clics"
            return f"{self.plataforma_etiqueta} · Ventas {self.revenue_txt} · {clics} {plural}"
        return f"{self.plataforma_etiqueta} · Gasto {self.cost_txt} · Ventas {self.revenue_txt}"

    @property
    def detalle_compacto(self) -> str:
        """Datos que la fila compacta no muestra y en tableta no tienen otro acceso.

        En movil se oculta: ahi manda la fila de dos lineas aprobada. Los clics
        ya viajan en la linea de «Gasto sin venta», asi que no se repiten.
        """
        partes: list[str] = []
        if self.estado_texto:
            partes.append(self.estado_texto)
        if self.estado is None or self.estado.clave != "gasto":
            clics = self.clicks_txt
            partes.append(f"{clics} {'clic' if clics == '1' else 'clics'}")
        partes.append(self.meta_texto)
        return " · ".join(partes)


@dataclass(frozen=True)
class Segmento:
    clave: str
    etiqueta: str
    n: int


@dataclass(frozen=True)
class TarjetaPlataforma:
    clave: str
    etiqueta: str
    moneda: str
    n: int
    meta: str
    acos: str
    acos_tono: str
    cost: str
    revenue: str
    clicks: str
    segmentos: tuple[Segmento, ...]
    unidades: tuple[str, ...]
    pujas: str


@dataclass(frozen=True)
class GrupoCampanas:
    clave: str
    etiqueta: str
    n: int
    abierto: bool
    filas: tuple[FilaVista, ...]


@dataclass(frozen=True)
class PresentacionCampanas:
    tarjetas: tuple[TarjetaPlataforma, ...]
    grupos: tuple[GrupoCampanas, ...]
    filas: tuple[FilaVista, ...]
    total: int
    mostradas: int
    vista: str
    hay_meli: bool


def _meta_tarjeta(filas: list[FilaVista]) -> tuple[str, Decimal | None]:
    vistos: list[str] = []
    for fila in filas:
        valor = _target_valor(fila.item)
        if valor is None or valor in vistos:
            continue
        vistos.append(valor)
    if not vistos:
        return "sin meta", None
    if len(vistos) > 1:
        return "varias metas", None
    unico = vistos[0]
    numero = _num(unico)
    if numero is None:
        return f"{unico} %" if not unico.rstrip().endswith("%") else unico, None
    return f"{numero:,.2f} %", numero


def _moneda(filas: list[FilaVista]) -> str:
    monedas = []
    for fila in filas:
        moneda = fila.item.get("moneda")
        if moneda and moneda not in monedas:
            monedas.append(moneda)
    if not monedas:
        return "—"
    if len(monedas) > 1:
        return "varias"
    return str(monedas[0])


def _regla_de_puja(item: dict) -> tuple[bool, str, str, str] | None:
    goal = item.get("goal")
    if not isinstance(goal, dict):
        return None
    return (
        bool(goal.get("enabled")),
        str(goal.get("mode") or ""),
        str(goal.get("floor")),
        str(goal.get("ceiling")),
    )


def _pujas(filas: list[FilaVista], plataforma: str, moneda: str) -> str:
    """Una sola linea por tarjeta con la regla del goal de plataforma."""
    if plataforma == "meli":
        return "Orbit no ajusta las pujas de Mercado Libre"
    reglas: list[tuple[bool, str, str, str]] = []
    for fila in filas:
        regla = _regla_de_puja(fila.item)
        if regla is not None and regla not in reglas:
            reglas.append(regla)
    if not reglas:
        return "Sin regla de puja configurada"
    if len(reglas) > 1:
        return "Varias reglas de puja"
    enabled, mode, floor, ceiling = reglas[0]
    if not enabled:
        cabeza = "Pujas automáticas apagadas"
    elif mode == "live":
        cabeza = "Pujas automáticas en vivo"
    else:
        cabeza = "Pujas automáticas en práctica"
    return f"{cabeza} · mínima {_dos_decimales(floor)} · máxima {_dos_decimales(ceiling)} {moneda}"


def _tarjeta(plataforma: str, filas: list[FilaVista]) -> TarjetaPlataforma:
    conteo = Counter(fila.estado.clave for fila in filas if fila.estado)
    costs = [_num((fila.item.get("metricas_30d") or {}).get("cost")) for fila in filas]
    revenues = [_num((fila.item.get("metricas_30d") or {}).get("ad_revenue")) for fila in filas]
    clicks = [_num((fila.item.get("metricas_30d") or {}).get("clicks")) for fila in filas]
    cost_sum = _suma(costs)
    rev_sum = _suma(revenues)
    meta_txt, meta_num = _meta_tarjeta(filas)
    if cost_sum is None or rev_sum is None:
        acos_txt, tono = "—", "neutro"
    elif rev_sum == 0:
        acos_txt, tono = "sin ventas", "sinventas"
    else:
        bruto = acos_texto(cost_sum, rev_sum)
        if bruto is None:
            acos_txt, tono = "—", "neutro"
        else:
            acos_txt = f"{bruto} %"
            if meta_num is None:
                tono = "neutro"
            elif Decimal(bruto) > meta_num:
                tono = "sobre"
            else:
                tono = "en"
    segmentos = tuple(
        Segmento(clave, etiqueta, conteo[clave]) for clave, etiqueta in _BARRA if conteo[clave] > 0
    )
    unidades = tuple(segmento.clave for segmento in segmentos for _ in range(segmento.n))
    moneda = _moneda(filas)
    return TarjetaPlataforma(
        clave=plataforma,
        etiqueta=etiqueta_de(plataforma, "plataforma"),
        moneda=moneda,
        n=len(filas),
        meta=meta_txt,
        acos=acos_txt,
        acos_tono=tono,
        cost=_texto_dinero(cost_sum),
        revenue=_texto_dinero(rev_sum),
        clicks=_texto_clicks(_suma(clicks)),
        segmentos=segmentos,
        unidades=unidades,
        pujas=_pujas(filas, plataforma, moneda),
    )


def _orden_plataformas(filas: tuple[FilaVista, ...]) -> list[tuple[str, list[FilaVista]]]:
    grupos: dict[str, list[FilaVista]] = {}
    for fila in filas:
        grupos.setdefault(fila.plataforma, []).append(fila)
    orden: list[tuple[str, list[FilaVista]]] = []
    for clave in _ORDEN_PLATAFORMA:
        if clave in grupos:
            orden.append((clave, grupos.pop(clave)))
    for clave in sorted(grupos):
        orden.append((clave, grupos[clave]))
    return orden


def presenta_campanas(items: list[dict], vista: str) -> PresentacionCampanas:
    """Tarjetas y grupos sobre `items` (form ya aplicado).

    Con una vista distinta de «todas» solo se pinta ese grupo, abierto. Las
    tarjetas siempre se calculan sobre la lista completa del formulario.
    """
    base = tuple(FilaVista(item, estado_de(item)) for item in items)
    if vista == "todas":
        visibles = base
    else:
        visibles = tuple(
            fila for fila in base if fila.estado is not None and fila.estado.clave == vista
        )
    grupos: list[GrupoCampanas] = []
    for clave, etiqueta, abierto in GRUPOS_ESTADO:
        if vista != "todas" and clave != vista:
            continue
        filas = tuple(fila for fila in visibles if fila.estado and fila.estado.clave == clave)
        if not filas:
            continue
        grupos.append(
            GrupoCampanas(
                clave=clave,
                etiqueta=etiqueta,
                n=len(filas),
                abierto=abierto or vista == clave,
                filas=filas,
            )
        )
    tarjetas = tuple(_tarjeta(clave, grupo) for clave, grupo in _orden_plataformas(base))
    return PresentacionCampanas(
        tarjetas=tarjetas,
        grupos=tuple(grupos),
        filas=visibles,
        total=len(base),
        mostradas=len(visibles),
        vista=vista,
        hay_meli=any(fila.plataforma == "meli" for fila in base),
    )


def _decimal_o_none(valor: str | None) -> Decimal | None:
    if valor is None:
        return None
    try:
        return Decimal(valor)
    except (InvalidOperation, ValueError):
        return None


def _valor_orden(item: dict, columna: str):
    """Valor TIPEADO para sort numerico (9 < 80). Hueco = None (regla 3)."""
    metricas = item.get("metricas_30d") or {}
    if columna == "nombre":
        return item.get("nombre")
    if columna == "estado":
        return item.get("status")
    if columna == "plataforma":
        return item.get("plataforma")
    if columna == "cost":
        return _decimal_o_none(metricas.get("cost"))
    if columna == "revenue":
        return _decimal_o_none(metricas.get("ad_revenue"))
    if columna == "clicks":
        return metricas.get("clicks")
    if columna == "acos":
        return _decimal_o_none(metricas.get("acos"))
    if columna == "target":
        te = item.get("target_efectivo") or {}
        return _decimal_o_none(te.get("valor")) or _decimal_o_none(te.get("minimo"))
    if columna == "procedencia":
        return (item.get("target_efectivo") or {}).get("peldano")
    return None


def _texto_filtro(item: dict, columna: str) -> str:
    """Texto de la celda para filtrar (lo que el dueno ve, no un id interno)."""
    metricas = item.get("metricas_30d") or {}
    if columna == "nombre":
        return item.get("nombre") or ""
    if columna == "clicks":
        clicks = metricas.get("clicks")
        return "" if clicks is None else str(clicks)
    if columna == "acos":
        if metricas.get("sin_ventas"):
            return "sin ventas"
        return metricas.get("acos") or ""
    if columna == "cost":
        return metricas.get("cost") or ""
    if columna == "revenue":
        return metricas.get("ad_revenue") or ""
    if columna == "target":
        valor = (item.get("target_efectivo") or {}).get("valor")
        return "" if valor is None else str(valor)
    if columna == "procedencia":
        return (item.get("target_efectivo") or {}).get("peldano") or ""
    return ""


def _pasa_filtro(item: dict, filtros: dict) -> bool:
    """AND de los filtros presentes. Plataforma/estado son igualdad exacta."""
    if filtros.get("plataforma") and item.get("plataforma") != filtros["plataforma"]:
        return False
    if filtros.get("estado") and item.get("status") != filtros["estado"]:
        return False
    pedido_clicks = filtros.get("clicks")
    if pedido_clicks:
        clicks = (item.get("metricas_30d") or {}).get("clicks")
        if clicks is None:
            return False
        if pedido_clicks.isdigit() or (
            pedido_clicks.startswith("-") and pedido_clicks[1:].isdigit()
        ):
            if clicks != int(pedido_clicks):
                return False
        elif pedido_clicks.casefold() not in str(clicks).casefold():
            return False
    for columna in ("nombre", "acos", "cost", "revenue", "target", "procedencia"):
        pedido = filtros.get(columna)
        if not pedido:
            continue
        if pedido.casefold() not in _texto_filtro(item, columna).casefold():
            return False
    return True


def filtra_y_ordena_campanas(
    items: list[dict],
    filtros: dict,
    ordenar: str | None,
    direccion: str | None,
) -> list[dict]:
    """Vista de la lista: filtra en memoria y ordena. No reimplementa SQL."""
    visibles = [item for item in items if _pasa_filtro(item, filtros)]
    if ordenar is None:
        return visibles
    presentes = [item for item in visibles if _valor_orden(item, ordenar) is not None]
    ausentes = [item for item in visibles if _valor_orden(item, ordenar) is None]
    reverso = direccion == "desc"
    presentes.sort(key=lambda item: _valor_orden(item, ordenar), reverse=reverso)
    return presentes + ausentes


def _params_vista(
    filtros: dict,
    ordenar: str | None,
    direccion: str | None,
    vista: str | None = None,
) -> dict:
    params = {
        "plataforma": filtros.get("plataforma"),
        "estado": filtros.get("estado"),
        "nombre": filtros.get("nombre"),
        "clicks": filtros.get("clicks"),
        "acos": filtros.get("acos"),
        "cost": filtros.get("cost"),
        "revenue": filtros.get("revenue"),
        "target": filtros.get("target"),
        "procedencia": filtros.get("procedencia"),
        "ordenar": ordenar,
        "dir": direccion,
    }
    if vista not in (None, "", "todas"):
        params["vista"] = vista
    return params


def vista_tabla_campanas(
    filtros: dict,
    ordenar: str | None,
    direccion: str | None,
    vista: str | None = None,
) -> dict:
    """Opciones del buscador y del panel «Filtros» (CSP: cero JS)."""
    ocultos = _params_vista(filtros, ordenar, direccion, vista)
    return {
        "filtros": filtros,
        "ordenar": ordenar,
        "dir": direccion,
        "columnas": tuple((clave, COLUMNAS_TEXTO[clave]) for clave in COLUMNAS_ORDEN),
        "plataformas": tuple(CANALES),
        "estados": ESTADOS_CAMPANA,
        "peldanos": PELDANOS_CASCADA,
        "vista_rapida": vista or "todas",
        "vistas": VISTAS_RAPIDAS_ORDEN,
        "activo": any(filtros.values()) or ordenar is not None or vista not in (None, "todas"),
        "hay_filtros": any(filtros.values()) or ordenar is not None,
        "href_limpiar": "/campanas",
        "ocultos_busqueda": tuple(
            (nombre, valor) for nombre, valor in ocultos.items() if nombre != "nombre" and valor
        ),
    }
