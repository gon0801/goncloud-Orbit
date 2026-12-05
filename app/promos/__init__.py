"""Promociones de Mercado Libre y Amazon (PROMOCIONES 01).

Solo lectura contra las plataformas: el paquete observa invitaciones y ofertas
vigentes y las guarda como historia append-only en `promo_observacion`. Cuando
algo depende del reloj o de la red, vive en `app.promos.meli`; el modelo de
dominio (`app.promos.modelo`) es puro.
"""
