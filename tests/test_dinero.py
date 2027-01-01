"""D.4: `dinero_de_real` hace lo mismo que las seis reglas viejas, aqui congeladas.

Cada regla vieja se copia tal como estaba en `6399332d` (costs, listings,
estimacion_insumos, ledger_plan x2 y fx) y se comparan una a una sobre el
mismo juego de valores: medios centavos, negativos, cero, notacion cientifica,
infinitos, NaN, booleanos, None y los limites de la columna.
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation

import pytest

from app import costs, estimacion_insumos, fx, ledger_plan, listings
from app.dinero import dinero_de_real

_CUATRO = Decimal("0.0001")
_OCHO = Decimal("0.00000001")
_RUIDO4 = Decimal("0.00001")
_RUIDO8 = Decimal("0.000000001")
_MAX = Decimal(10) ** 10

# --- copias congeladas de las seis reglas viejas ---------------------------


def viejo_costs(costo):
    if costo is None or not math.isfinite(costo) or costo <= 0:
        return None, "costo cero o nulo (dato faltante)"
    valor = Decimal(str(costo))
    if valor >= _MAX:
        return None, "costo fuera de rango NUMERIC(14,4)"
    if abs(valor - valor.quantize(_CUATRO)) >= _RUIDO4:
        return None, "costo con mas de 4 decimales"
    if Decimal(str(costo)).quantize(_CUATRO) <= 0:
        return None, "costo cero o nulo (dato faltante)"
    return Decimal(str(costo)).quantize(_CUATRO), None


def viejo_listings(precio):
    if precio is None:
        return None, None
    if not math.isfinite(precio) or precio <= 0:
        return None, "precio no positivo (dato faltante)"
    valor = Decimal(str(precio))
    if abs(valor) >= _MAX:
        return None, "precio fuera de rango NUMERIC(14,4)"
    if abs(valor - valor.quantize(_CUATRO)) >= _RUIDO4:
        return None, "precio con mas de 4 decimales (dato faltante)"
    cuantizado = valor.quantize(_CUATRO)
    if cuantizado <= 0:
        return None, "precio no positivo (dato faltante)"
    return cuantizado, None


def viejo_estimacion(precio):
    if precio is None:
        return None, None
    if not math.isfinite(precio) or precio <= 0:
        return None, "precio no positivo (dato faltante)"
    valor = Decimal(str(precio))
    if abs(valor) >= _MAX:
        return None, "precio fuera de rango NUMERIC(14,4)"
    if abs(valor - valor.quantize(_CUATRO)) >= _RUIDO4:
        return None, "precio con mas de 4 decimales (dato faltante)"
    cuantizado = valor.quantize(_CUATRO)
    if cuantizado <= 0:
        return None, "precio no positivo (dato faltante)"
    return cuantizado, None


def viejo_ledger_amount(amount):
    valor = Decimal(str(amount))
    if not valor.is_finite():
        return None
    if abs(valor) >= _MAX:
        return None
    try:
        cuantizado = valor.quantize(_CUATRO)
    except InvalidOperation:
        return None
    if abs(valor - cuantizado) >= _RUIDO4:
        return None
    return cuantizado


def viejo_ledger_payload(raw):
    if raw is None:
        return None
    try:
        valor = Decimal(str(raw))
    except Exception:
        return None
    if not valor.is_finite():
        return None
    if abs(valor) >= _MAX:
        return None
    try:
        cuantizado = valor.quantize(_CUATRO)
    except InvalidOperation:
        return None
    if abs(valor - cuantizado) >= _RUIDO4:
        return None
    if cuantizado < 0:
        return None
    return cuantizado


def viejo_fx(rate):
    if rate is None or not math.isfinite(rate) or rate <= 0:
        return None, "rate no positivo o nulo (dato faltante)"
    valor = Decimal(str(rate))
    if abs(valor) >= _MAX:
        return None, "rate fuera de rango NUMERIC(18,8)"
    try:
        cuantizado = valor.quantize(_OCHO)
    except Exception:
        return None, "rate fuera de rango NUMERIC(18,8)"
    if abs(valor - cuantizado) >= _RUIDO8:
        return None, "rate con mas de 8 decimales"
    if cuantizado <= 0:
        return None, "rate no positivo o nulo (dato faltante)"
    return cuantizado, None


# --- las funciones de hoy --------------------------------------------------


def nuevo_costs(valor):
    fila = costs.FilaCosto(
        sku="SKU-1",
        costo=valor,
        moneda="MXN",
        inicio="2026-01-01",
        fin=None,
        creado="2026-01-01",
    )
    motivo = costs._motivo_rechazo(fila)
    if motivo is not None:
        return None, motivo
    return dinero_de_real(valor)[0], None


def nuevo_fx(valor):
    fila = fx.FilaOrigenFx(rate_date="2026-01-01", base="MXN", quote="USD", rate=valor)
    motivo = fx._motivo_skip(fila)
    if motivo is not None:
        return None, motivo
    tasa = fx.mapear_destino(fila)
    return tasa.rate, None


def nuevo_ledger_payload(raw):
    return ledger_plan._money_from_payload(
        {"ItemPrice": {"CurrencyCode": "MXN", "Amount": raw}}, "ItemPrice", "MXN"
    )


# Valores: los dos signos de cero, medios centavos en los dos sentidos,
# notacion cientifica, los dos bordes de la columna y lo que no es numero.
VALORES = [
    0.0,
    0,
    -0.0,
    1.0,
    116.0,
    0.1,
    0.01,
    0.005,
    0.00005,
    0.00004,
    0.000004,
    0.0000004,
    0.00000004,
    0.000000004,
    5e-05,
    1e-05,
    9.9999e-06,
    1.00005,
    1.00004,
    1.2345,
    1.23456,
    1234.5678,
    16.93456789,
    16.934567891,
    -1.0,
    -5,
    -0.00005,
    -0.000004,
    1e5,
    1e-8,
    1e-9,
    9999999999.9999,
    9999999999.9998,
    1e10,
    1e30,
    -1e30,
    1e100,
    1e-300,
    float("nan"),
    float("inf"),
    float("-inf"),
    Decimal("1.2345"),
    Decimal("1.23456"),
    Decimal("0.000004"),
    Decimal("1e-5"),
    None,
]
# El Amount de SP-API tambien llega como texto: solo `_money_from_payload` lo admite.
TEXTOS = ["116.0", "1.2345", "0.00004", "1e-5", "nan", "Infinity", "-1.00"]


def _corre(fn, valor):
    """(ok, resultado) o (excepcion, None) para comparar tambien donde el viejo reventaba."""
    try:
        return "ok", fn(valor)
    except InvalidOperation:
        return "excepcion", None


@pytest.mark.parametrize("valor", VALORES)
def test_costs_conserva_la_regla_vieja(valor):
    estado_v, viejo = _corre(viejo_costs, valor)
    nuevo = nuevo_costs(valor)
    if estado_v == "excepcion":
        # Declarado: solo un booleano llegaba a `Decimal(str(True))`; antes reventaba.
        assert isinstance(valor, bool)
        assert nuevo == (None, "costo cero o nulo (dato faltante)")
        return
    assert nuevo == viejo


@pytest.mark.parametrize("valor", VALORES)
def test_listings_conserva_la_regla_vieja(valor):
    estado_v, viejo = _corre(viejo_listings, valor)
    nuevo = listings._precio_decimal(valor)
    if estado_v == "excepcion":
        assert isinstance(valor, bool)
        assert nuevo == (None, "precio con mas de 4 decimales (dato faltante)")
        return
    assert nuevo == viejo


@pytest.mark.parametrize("valor", VALORES)
def test_estimacion_conserva_la_regla_vieja(valor):
    estado_v, viejo = _corre(viejo_estimacion, valor)
    nuevo = estimacion_insumos.normalizar_precio(valor)
    if estado_v == "excepcion":
        assert isinstance(valor, bool)
        assert nuevo == (None, "precio con mas de 4 decimales (dato faltante)")
        return
    assert nuevo == viejo


@pytest.mark.parametrize("valor", VALORES)
def test_fx_conserva_la_regla_vieja(valor):
    estado_v, viejo = _corre(viejo_fx, valor)
    nuevo = nuevo_fx(valor)
    if estado_v == "excepcion":
        assert isinstance(valor, bool)
        assert nuevo == (None, "rate con mas de 8 decimales")
        return
    assert nuevo == viejo


@pytest.mark.parametrize("valor", VALORES + TEXTOS)
def test_ledger_payload_conserva_la_regla_vieja(valor):
    assert nuevo_ledger_payload(valor) == viejo_ledger_payload(valor)


@pytest.mark.parametrize("valor", VALORES)
def test_ledger_amount_conserva_la_regla_vieja(valor):
    """La regla vieja del amount del libro es hoy `dinero_de_real` sin regla de signo."""
    estado_v, viejo = _corre(viejo_ledger_amount, valor)
    nuevo = dinero_de_real(valor)[0]
    if estado_v == "excepcion":
        # Declarado: caracteres/booleanos/None revientan en la copia vieja; el
        # llamador real ya filtro el tipo antes, y aqui ahora sale None.
        assert nuevo is None
        return
    assert nuevo == viejo


def test_dinero_de_real_devuelve_el_decimal_o_el_motivo():
    assert dinero_de_real(116.0) == (Decimal("116.0000"), None)
    assert dinero_de_real(0.00005) == (None, "mas_decimales")
    assert dinero_de_real(0.000004) == (Decimal("0.0000"), None)
    assert dinero_de_real(1e-5) == (None, "mas_decimales")
    assert dinero_de_real(-1.0) == (Decimal("-1.0000"), None)
    assert dinero_de_real(0) == (Decimal("0.0000"), None)
    assert dinero_de_real(None) == (None, "no_numerico")
    assert dinero_de_real(True) == (None, "no_numerico")
    assert dinero_de_real(float("nan")) == (None, "no_finito")
    assert dinero_de_real(float("inf")) == (None, "no_finito")
    assert dinero_de_real(1e10) == (None, "fuera_de_rango")
    assert dinero_de_real(16.93456789, decimales=8) == (Decimal("16.93456789"), None)
    assert dinero_de_real(16.934567891) == (None, "mas_decimales")


@pytest.mark.parametrize("valor", VALORES)
def test_cuando_hay_decimal_es_finito_y_cabe_en_la_columna(valor):
    monto, motivo = dinero_de_real(valor)
    if monto is None:
        assert motivo in ("no_numerico", "no_finito", "fuera_de_rango", "mas_decimales")
        return
    assert motivo is None
    assert monto.is_finite()
    assert abs(monto) < _MAX
    assert monto == monto.quantize(_CUATRO)
