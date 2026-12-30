"""Paquete del subsistema MeLi Ads 01 (propuestas de Mercado Libre Ads).

Alcance innegociable: SOLO LECTURA / PROPUESTAS. Ningun modulo de este paquete
escribe campanas, anuncios ni presupuestos en Mercado Libre, ni toca
`ads_metric_observation` (sus filas de meli son historia congelada) ni
`apply_queue` (liberador de Amazon). El despliegue llega solo hasta `shadow`.
"""
