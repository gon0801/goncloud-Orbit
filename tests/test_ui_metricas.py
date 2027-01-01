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
        "Ojo: 1 de esos 1 días caen en la ventana inmadura (19 nov a 26 nov); "
        "Amazon puede atribuir ventas hasta 7 días después del clic."
    )
    assert "2026-11-19" not in pendientes[0]["caveat"]


def test_delta_mini_sin_asterisco_escribe_el_motivo_con_los_dias():
    """C.3a (P2 6): sin delta y con motivo, «antes X, con 6 de 7 dias»."""
    from app.ui_metricas import _delta_mini

    assert _delta_mini(
        None,
        "$5,747.00",
        "%",
        motivo="cobertura_distinta",
        dias_con_dato=6,
        dias=7,
    ) == ("flat", "antes $5,747.00, con 6 de 7 días")
    assert _delta_mini(None, "$5,747.00", "%") == ("flat", "antes $5,747.00")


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
