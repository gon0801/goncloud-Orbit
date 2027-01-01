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
