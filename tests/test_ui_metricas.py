"""Totales de presentacion: no mezclar monedas ni rellenar huecos."""

from app import ui_metricas


def test_inertes_separa_monedas_y_no_confunde_espera_desconocida():
    items = [
        {
            "moneda": "MXN",
            "gasto_90d": "0.10",
            "en_espera": False,
            "clasificacion": "zombie",
            "archivable_desde": "2026-01-01",
        },
        {
            "moneda": "USD",
            "gasto_90d": "0.20",
            "en_espera": True,
            "clasificacion": "zombie",
            "archivable_desde": "2027-01-01",
        },
        {
            "moneda": "MXN",
            "gasto_90d": None,
            "en_espera": None,
            "clasificacion": "zombie",
            "archivable_desde": None,
        },
    ]
    resultado = ui_metricas.kpis_inertes(items)
    assert resultado["gasto"] == {"MXN": "0.10", "USD": "0.20"}
    assert resultado["hojas"] == 3
    assert resultado["en_espera"] == 1
    assert resultado["sin_antiguedad"] == 1


def test_pendientes_leen_las_fechas_en_corto_como_el_resto_de_la_pantalla():
    contrato = {
        "canales": {
            "amazon_mx": {
                "moneda": "MXN",
                "dias": 8,
                "totals": {
                    "cost": "10.0000",
                    "ad_revenue": "0.0000",
                    "clicks": 5,
                    "orders": 0,
                    "acos": None,
                    "roas": None,
                    "sin_ventas": True,
                },
                "comparison": {},
                "series": [
                    {
                        "fecha": "2026-11-19",
                        "cost": "10.0000",
                        "ad_revenue": "0.0000",
                        "clicks": 5,
                        "orders": 0,
                        "inmaduro": True,
                        "ma7": {
                            "cost": "10.0000",
                            "ad_revenue": "0.0000",
                            "clicks": 5,
                            "orders": 0,
                        },
                    }
                ],
                "coverage": {
                    "dias": 8,
                    "dias_con_dato": 1,
                    "completo": False,
                    "por_metrica": {"orders": True},
                },
                "maduracion": {
                    "aplica": True,
                    "ventana_inmaduros": {"desde": "2026-11-19", "hasta": "2026-11-26"},
                    "motivo": None,
                },
            }
        },
        "metas_acos": {},
    }
    pendientes = ui_metricas.vista_resumen(contrato)["que_revisar"]
    assert len(pendientes) == 1
    assert pendientes[0]["caveat"] == (
        "Ojo: 1 de esos 1 días son del 19 nov al 26 nov y aún pueden cambiar; "
        "Amazon puede atribuir ventas hasta 7 días después del clic."
    )
    assert "2026-11-19" not in pendientes[0]["caveat"]


def test_delta_mini_dice_que_periodo_esta_incompleto_con_el_conteo_de_su_metrica():
    """Sin asterisco y sin delta, el texto nombra el periodo que esta incompleto."""
    from app.ui_metricas import _delta_mini

    assert _delta_mini(
        None,
        "$3,007.25",
        "%",
        motivo="cobertura_distinta",
        dias_con_dato=30,
        dias=30,
        dias_con_dato_previos=29,
        dias_previos=30,
    ) == ("flat", "antes $3,007.25, con 29 de 30 días")
    assert _delta_mini(
        None,
        "$3,007.25",
        "%",
        motivo="cobertura_distinta",
        dias_con_dato=6,
        dias=7,
        dias_con_dato_previos=7,
        dias_previos=7,
    ) == ("flat", "este periodo tiene 6 de 7 días; antes $3,007.25")
    assert _delta_mini(
        None,
        "$3,007.25",
        "%",
        motivo="cobertura_distinta",
        dias_con_dato=6,
        dias=7,
        dias_con_dato_previos=5,
        dias_previos=7,
    ) == ("flat", "este periodo tiene 6 de 7 días; antes $3,007.25, con 5 de 7 días")
    assert _delta_mini(None, "$5,747.00", "%") == ("flat", "antes $5,747.00")


def test_delta_mini_usa_el_conteo_de_la_metrica_de_su_tarjeta():
    """Cada tarjeta dice los dias de SU metrica, no un conteo comun a todas."""
    from app.ui_metricas import _tarjeta_canal

    bloque = {
        "moneda": "MXN",
        "dias": 30,
        "totals": {
            "cost": "900.0000",
            "ad_revenue": "2900.0000",
            "clicks": 10,
            "orders": 2,
            "acos": None,
            "roas": None,
            "sin_ventas": False,
            "dias_con_dato": 30,
            "dias_cost": 30,
            "dias_ad_revenue": 29,
            "dias_clicks": 30,
            "dias_pares": 29,
            "dinero_alineado": False,
        },
        "comparison": {
            "dias": 30,
            "totals": {
                "cost": "800.0000",
                "ad_revenue": "3007.2500",
                "clicks": 10,
                "orders": 2,
                "acos": None,
                "roas": "3.75",
                "sin_ventas": False,
                "dias_con_dato": 30,
                "dias_cost": 29,
                "dias_ad_revenue": 30,
                "dias_clicks": 30,
                "dias_pares": 29,
                "dinero_alineado": False,
            },
            "variacion": {
                "cost_pct": None,
                "ad_revenue_pct": None,
                "clicks_pct": "0.00",
                "acos_pp": None,
                "roas_delta": None,
                "comparable": False,
                "motivo": "cobertura_distinta",
                "motivo_por_metrica": {
                    "cost_pct": "cobertura_distinta",
                    "ad_revenue_pct": "cobertura_distinta",
                    "clicks_pct": None,
                    "acos_pp": "cobertura_distinta",
                    "roas_delta": "cobertura_distinta",
                },
            },
        },
        "series": [],
        "coverage": {"dias_con_dato": 30, "completo": True},
    }
    tarjeta = _tarjeta_canal("amazon_mx", bloque, None)
    assert tarjeta["gasto_delta_texto"] == "antes $800.00, con 29 de 30 días"
    assert tarjeta["ventas_delta_texto"] == "este periodo tiene 29 de 30 días; antes $3,007.25"
    assert tarjeta["roas_delta_texto"] == (
        "este periodo tiene 29 de 30 días; antes 3.75×, con 29 de 30 días"
    )
    assert tarjeta["clicks_delta_texto"] == "0.00%"


def test_ultima_semana_se_ordena_por_cambio_porcentual_del_gasto():
    """C.3a (P2 11): manda el cambio porcentual del gasto, no el monto."""
    from app.ui_metricas import _item_ultima_semana

    def _bloque(cost_prev: int, cost_ult: int, moneda: str) -> dict:
        series = []
        for i in range(14):
            cost = cost_prev if i < 7 else cost_ult
            series.append(
                {
                    "fecha": f"2027-01-{i + 1:02d}",
                    "cost": str(cost),
                    "ad_revenue": str(cost * 10),
                    "clicks": 1,
                    "orders": 1,
                }
            )
        return {"moneda": moneda, "dias": 14, "series": series, "maduracion": {"aplica": False}}

    mx = _item_ultima_semana("amazon_mx", _bloque(100, 105, "MXN"))
    us = _item_ultima_semana("amazon_us", _bloque(10, 15, "USD"))
    assert mx is not None and us is not None
    assert us[0] > mx[0]


def _totales_filas_viejo(filas: list[dict], dias_rango: int) -> dict:
    """Copia congelada de la regla que tenia `ui_metricas` antes de D.4."""
    from app.dashboard_resumen import acos_texto, agrega_filas, roas_texto

    agregado = agrega_filas(filas)
    alineado = agregado.dinero_alineado
    return {
        "cost": f"{agregado.cost:.4f}" if agregado.cost is not None else None,
        "ad_revenue": f"{agregado.ad_revenue:.4f}" if agregado.ad_revenue is not None else None,
        "clicks": agregado.clicks,
        "orders": agregado.orders,
        "acos": acos_texto(agregado.cost, agregado.ad_revenue) if alineado else None,
        "roas": roas_texto(agregado.cost, agregado.ad_revenue) if alineado else None,
        "sin_ventas": (
            agregado.ad_revenue is not None
            and agregado.ad_revenue == 0
            and agregado.dias_ad_revenue == dias_rango
        ),
        "dias_con_dato": agregado.dias_con_dato,
        "dias_cost": agregado.dias_cost,
        "dias_ad_revenue": agregado.dias_ad_revenue,
        "dias_clicks": agregado.dias_clicks,
        "dinero_alineado": alineado,
    }


def test_los_totales_de_la_serie_salen_de_los_totales_del_resumen():
    """D.4: `_totales_filas` desaparece; la serie usa `totales_dias` con los mismos numeros."""
    from decimal import Decimal

    from app.dashboard_resumen import totales_dias

    assert not hasattr(ui_metricas, "_totales_filas")
    casos = [
        [
            {"cost": "10.0000", "ad_revenue": "25.0000", "clicks": 3, "orders": 1},
            {"cost": "5.5000", "ad_revenue": "0.0000", "clicks": 2, "orders": 0},
        ],
        [
            {"cost": "0.0000", "ad_revenue": "0.0000", "clicks": 0, "orders": 0},
            {"cost": None, "ad_revenue": None, "clicks": None, "orders": None},
        ],
        [
            {"cost": "10.0000", "ad_revenue": "80.0000", "clicks": 4, "orders": 2},
            {"cost": "10.0000", "ad_revenue": None, "clicks": 4, "orders": None},
        ],
        [],
    ]
    for filas in casos:
        nuevo = totales_dias(filas, 2)
        viejo = _totales_filas_viejo(filas, 2)
        for clave in ("cost", "ad_revenue"):
            esperado = None if viejo[clave] is None else Decimal(viejo[clave])
            obtenido = None if nuevo[clave] is None else Decimal(nuevo[clave])
            assert obtenido == esperado, (clave, filas)
        for clave in (
            "clicks",
            "orders",
            "acos",
            "roas",
            "sin_ventas",
            "dias_con_dato",
            "dias_cost",
            "dias_ad_revenue",
            "dias_clicks",
            "dinero_alineado",
        ):
            assert nuevo[clave] == viejo[clave], (clave, filas)


def test_la_tarjeta_ya_no_lleva_las_rutas_del_spark():
    """D.4: `_spark_paths` y las claves que ninguna plantilla leia desaparecen."""
    from app.ui_metricas import _tarjeta_canal

    assert not hasattr(ui_metricas, "_spark_paths")
    bloque = {"moneda": "MXN", "dias": 7, "totals": {}, "comparison": {}, "series": []}
    tarjeta = _tarjeta_canal("amazon_mx", bloque, None)
    assert not ({"color_spark", "spark_linea", "spark_area"} & set(tarjeta))
