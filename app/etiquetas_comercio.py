"""Vocabularios de comercio de `app.etiquetas`. Hoja de datos PURA."""

from __future__ import annotations

MOTIVO_PRECIO: dict[str, str] = {
    "precio_divergente": "precio observado distinto del publicado",
    "moneda_divergente": "moneda distinta entre observación y escenario",
    "precio_sin_observar": "sin observación de precio del día",
    "precio_ausente": "sin precio publicado",
    "fee_ausente": "sin cotización de comisión",
    "fee_no_lineal": "comision no lineal",
    "fee_error": "falla de comision",
    "impuesto_fee_pendiente": "impuesto pendiente en la comision",
    "escenario_incoherente": "la cuenta tiene números que no cuadran: hay que revisarla",
    "estimacion_motivo_desconocido": "motivo de estimación desconocido",
    "ingreso_no_positivo": "ingreso no positivo",
    "precio_no_cubre_costo": "precio bajo el piso de rentabilidad",
    "precio_mayor_al_doble": "el precio objetivo supera el doble del precio actual",
    "sobre_goal_sin_perdida": "por encima del objetivo sin perdida",
    "ledger_hueco": "ventas sin dato (libro rezagado)",
    "historia_corta": "historia de ventas corta",
    "sin_dato": "sin dato",
    "ventas_sin_dato": "ventas sin dato",
    "oferta_desactualizada": "oferta sin observación reciente",
    "oferta_ausente": "sin oferta de publicación",
    "fx_desactualizado": "tipo de cambio desactualizado",
    "n15_insuficiente": "ventas de 15 días insuficientes",
    "u60_bajo_minimo": "unidades de 60 días bajo el mínimo",
    "racha_incompleta": "racha de señal incompleta",
    "ventana_60_excluida": "ventana de 60 días excluida",
    "dia_no_disponible": "día no disponible",
    "dia_sin_observacion": "día sin observación",
    "venta_sin_publicacion": "venta sin publicación",
    "evidencia_insuficiente": "evidencia insuficiente",
    "no_converge": "sigue cambiando en la misma dirección sin acercarse a la meta",
    "perdiendo_tras_subida": "perdiendo tras la subida",
    "api_error": "falla de la API",
    "no_confirmado": "no confirmado por la observación",
    "buy_box_perdida": "buy box perdida",
    "cooldown": "enfriamiento entre cambios",
    "en_tolerancia": "dentro de la tolerancia",
    "movimiento_minimo": "movimiento bajo el mínimo",
    "sin_decision": "sin decisión",
    "sin_listing": "sin publicación",
    "sin_miembros_activos": "publicación sin variantes activas",
    "catalogo_desactualizado": "catálogo desactualizado",
    "no_a_la_venta": "no está a la venta",
    "en_promocion": "en promoción: no se mueve el precio",
    "canal_sin_dato": "canal sin dato",
    "desconocido": "desconocido",
    "universo_apagado": "motor apagado en este canal",
}

ESTADO_PRECIO: dict[str, str] = {
    "subir": "subida",
    "bajar": "bajada",
    "mantener": "mantenido",
    "no_evaluado": "no evaluado",
    "goal_inalcanzable": "objetivo inalcanzable",
    "frenado": "frenado",
    "no_confirmado": "no confirmado",
    "buy_box_perdida": "buy box perdida",
}

ESTADO_CAMBIO_PRECIO: dict[str, str] = {
    "pendiente": "pendiente de confirmación",
    "enviado": "enviado",
    "error": "en error",
    "confirmado": "confirmado",
    "no_confirmado": "no confirmado por la observación",
}

CAUSA_COMPUERTA: dict[str, str] = {
    "movimiento_masivo": "movimiento masivo",
    "insumo_sistemico": "insumo sistemico",
}

# El insumo sale en el aviso de Telegram y "costo" literal esta vetado en
# esos textos (DoD S.6 de REPRICING), asi que viaja como "coste".
INSUMO_COMPUERTA: dict[str, str] = {
    "costo": "coste",
    "envio": "envio",
    "retencion": "retencion",
    "fx": "fx",
    "fee_fijo": "comision fija",
    "fee_variable": "comision variable",
}

ESTADO_DISPONIBILIDAD: dict[str, str] = {
    "positivo": "Con stock",
    "cero": "Stock en 0",
    "desconocido": "Desconocido",
    "sin_verificar": "Sin verificar",
}

ESTADO_OFERTA_DESTACADA: dict[str, str] = {
    "propia": "propia",
    "ajena": "otro vendedor",
    "sin_ofertas": "sin ofertas",
    "sin_ganador": "sin ganador",
    "sin_verificar": "sin verificar",
}

# Estado de la contribucion estimada (estimacion_venta.calcula).
ESTADO_ESTIMACION: dict[str, str] = {
    "disponible": "Disponible",
    "incompleta": "Incompleta",
    "desactualizada": "Desactualizada",
    "identidad_ambigua": "Identidad ambigua",
    "vencido": "Vencido",
}

MOTIVO_ESTIMACION: dict[str, str] = {
    "cambio_costo": "cambió el costo",
    "cambio_precio": "cambió el precio",
    "cambio_producto": "cambió el producto",
    "cambio_sku": "cambió el SKU",
    "costo_ambiguo": "Hay más de un costo posible para el producto",
    "costo_ausente": "Falta el costo del producto",
    "costo_base_fiscal_ausente": "Falta la base fiscal del costo",
    "costo_desactualizado": "El costo no corresponde a la corrida del día",
    "costo_impuesto_incompatible": "El costo incluye impuesto incompatible",
    "costo_invalido": "El costo del producto no es válido",
    "costo_no_vigente": "El costo no está vigente en la fecha de valoración",
    "envio_sin_historia": "Sin historia de envíos para calcular la logística",
    "fee_ausente": "Falta la cotización de comisiones",
    "fee_incompatible": "La cotización de comisiones no concilia",
    "fee_invalido": "La cotización de comisiones no es válida",
    "fee_item_error": "Amazon devolvió un error al cotizar la comisión",
    "fee_no_disponible": "Comisión no disponible",
    "fee_universo_no_soportado": "Amazon no cotiza comisiones para este canal",
    "fx_ausente": "Falta el tipo de cambio",
    "fx_desactualizado": "El tipo de cambio no es del día",
    "fx_direccion_invalida": "El tipo de cambio no apunta a la moneda de venta",
    "fx_tasa_invalida": "La tasa de cambio no es válida",
    "identidad_ambigua": "Hay más de una oferta compatible",
    "impuesto_fee_pendiente": "La cotización trae impuesto pendiente de política",
    "logistica_fbm_pendiente": "Falta la logística de envío propio",
    "oferta_ausente": "Falta la oferta de publicación",
    "oferta_desactualizada": "La oferta de publicación ya no está vigente",
    "oferta_futura": "La oferta de publicación tiene fecha después del corte",
    "politica_ambigua": "Hay más de una política aplicable",
    "politica_ausente": "Falta la política de cálculo",
    "politica_invalida": "La política de cálculo no es válida",
    "politica_no_vigente": "La política de cálculo no está vigente",
    "precio_ausente": "Falta el precio de publicación",
    "precio_invalido": "El precio de publicación no es válido",
    "universo_no_soportado": "El canal o mercado no está en el universo liberado",
    "us_sin_politica_prospectiva": "Amazon US aún no tiene política de cálculo",
    "valoracion_desactualizada": "La fecha de valoración no coincide con el corte",
    "variantes_sin_mapear": "Hay variantes del producto sin asignar",
}

EXCLUSION_ESTIMACION: dict[str, str] = {
    "ads": "publicidad",
    "reembolsos": "reembolsos",
    "almacenamiento": "almacenamiento",
    "devoluciones": "devoluciones",
    "costos_periodicos": "costos periódicos",
    "gastos_generales": "gastos generales",
}
COMPONENTE_ESTIMACION: dict[str, str] = {
    "costo_original": "Costo original",
    "costo_normalizado": "Costo en la moneda de venta",
    "fx": "Tipo de cambio",
    "precio_bruto": "Precio con impuestos",
    "ingreso_normalizado": "Ingreso sin impuestos",
    "envio_cobrado": "Envío cobrado al cliente",
    "fee_total": "Comisiones de Amazon",
    "fee_iva_referral": "IVA de comisión (16%)",
    "logistica": "Logística",
    "isr": "Retención de ISR",
    "retencion_iva": "Retención de IVA",
    "retencion_iva_conciliacion": "Retención de IVA",
}

RESULTADO_RETIRO: dict[str, str] = {
    "retirado": "retirado",
    "adoptado": "ya estaba pausado: queda adoptado",
    "ya_retirado": "ya estaba retirado",
    "cerrado": "archivado o inexistente en Amazon",
    "pendiente": "sin confirmar: se reintenta",
    "rechazado": "Amazon lo rechazó",
    "no_existe": "no existe en Amazon",
    "archivado": "archivado en Amazon",
}

RESULTADO_REGRESO: dict[str, str] = {
    "repuesto": "regresado",
    "recreado": "recreado",
    "ya_repuesto": "ya estaba regresado",
    "adoptado_sin_reposicion": "adoptado: Orbit lo encontró ya pausado",
    "requiere_recreacion": "archivado en Amazon: regresar no lo recrea",
    "no_requiere_recreacion": "no está archivado: usa regresar",
    "fallo": "no se pudo",
}

ACCION_SIEMBRA: dict[str, str] = {
    "sembrar": "Poner meta",
    "reemplazar": "Cambiar meta",
    "cerrar": "Quitar meta",
    "nada": "Sin cambio",
}

BLOQUEO_SIEMBRA: dict[str, str] = {
    "sin_escenario": "sin margen de hoy que copiar",
    "fuera_de_banda": "el margen de hoy queda fuera de la banda permitida",
    "salto_mayor_25": "el precio objetivo se aleja más de 25 % del actual",
    "sin_referencia": "sin precio objetivo de referencia",
    "live_sin_escenario": "no se enciende en vivo sin margen de hoy",
    "sin_cambio": "ya tiene esa meta y ese modo",
}

MOTIVO_SIEMBRA: dict[str, str] = {
    "sin_escenario": "sin escenario de margen",
    "oferta_ausente": "falta la oferta de publicación",
    "fee_no_utilizable": "la comisión no se puede usar",
    "margen_vencido": "el margen calculado tiene más de 48 horas",
    "margen_invalidado": "el último cálculo ya no da margen",
}

MOTIVO_PRODUCTO: dict[str, str] = {
    "sin_fraccion": "sin la fracción del margen configurada para la plataforma",
    "sin_margen": "sin margen medido en la ventana",
    "cobertura_baja": "cobertura de costos bajo el mínimo",
    "ventana_corta": "pocos días con venta en la ventana",
    "ledger_rancio": "las ventas del libro llevan más de 3 días sin actualizarse",
    "margen_no_positivo": "margen medido cero o negativo: no es una meta de cero",
    "halo_sin_margen": "ventas de otros productos: su margen no es el del producto",
    "sku_distinto_en_asin": "otro producto con gasto en el ASIN del producto",
    "halo_sin_madurar": "las ventas de otros productos de menos de 30 días todavía pueden cambiar",
    "sin_grupo_apto": (
        "ningún grupo de anuncios es solo de este producto: la meta no llega a ninguna puja"
    ),
    "grupo_no_apto": "el grupo de anuncios no es solo de este producto o no está comprobado",
    "ads_con_metrica_ausente": "una fecha del reporte trae una métrica ausente: no se puede sumar",
    "fecha_desconocida": "una fecha sin fila ni cobertura demostrada de la ingesta",
    "fecha_inmadura": "una fecha todavía sin su reobservación de 30 días",
    "sin_filas_en_ventana": "el producto no tiene ninguna fila en la ventana",
    "vendio_en_ventana": "el producto vendió en la ventana de la pausa",
    "venta_otro_sku": "hay ventas de otros productos en la ventana: no son cero ventas",
    "venta_reciente_producto": "una venta reciente del producto aún no madura: la pausa espera",
    "venta_reciente_sin_medir": "un día reciente sin dato completo del reporte: la pausa espera",
    "bajo_limites": "no llega a los clics o al gasto mínimos de la pausa",
    "impulso_abierto": "el producto tiene un impulso en curso: sus anuncios los maneja ese impulso",
    "sin_anuncios_elegibles": "ningún anuncio del producto está al alcance de la pausa",
    "goal_no_live": "la meta de su campaña no está encendida en vivo",
    "alta_en_ventana": "el anuncio no existía antes de la ventana",
    "sin_actividad_en_ventana": "el anuncio no aparece en las filas de la ventana",
    "clave_en_vuelo": "el anuncio ya tiene una pausa en la cola o un veto vigente",
    "regresado_por_ti": "lo regresaste hace menos de 7 días",
    "sin_historia": "la ventana es anterior al primer dato del reporte de productos: no es cero",
}

# ENVIOS 01 (envios.estado): estado, tipo logistico y motivo de atencion.
ESTADO_ENVIO: dict[str, str] = {
    "pendiente": "Pendiente",
    "por_despachar": "Por despachar",
    "en_camino": "En camino",
    "en_reparto": "En reparto",
    "esperando_recoleccion": "Esperando recolección en agencia",
    "entregado": "Entregado",
    "enviado_sin_confirmacion": "Enviado, sin confirmación de entrega",
    "problema": "Con problema",
    "en_devolucion": "En devolución",
    "devuelto": "Devuelto",
    "cancelado": "Cancelado",
    "cerrado_sin_confirmar": "Cerrado por vencimiento, sin confirmar entrega",
    "sin_clasificar": "Sin clasificar",
}

TIPO_ENVIO: dict[str, str] = {
    "amazon_fba": "Envía Amazon (FBA)",
    "amazon_fbm": "Envías tú (Amazon FBM)",
    "meli_full": "Mercado Libre Full",
    "meli_flex": "Mercado Libre Flex",
    "meli_envios": "Mercado Envíos",
}

MOTIVO_ENVIO: dict[str, str] = {
    "problema_entrega": "Problema o devolución en la entrega",
    "despacho_vencido": "Despacho atrasado",
    "entrega_vencida": "Entrega atrasada",
}

# PROMOCIONES 01 P5: la pantalla /promociones. Quien paga, el veredicto, el
# porque de «sin datos» y el estado de cada oferta, en espanol de usuario.
PAGA_PROMO: dict[str, str] = {
    "vendedor": "Tú pagas todo el descuento",
    "compartido": "El descuento se comparte con la plataforma",
    "plataforma": "La plataforma paga todo el descuento",
    "desconocido": "No sabemos quién paga",
}

VEREDICTO_PROMO: dict[str, str] = {
    "te_cuesta_poco": "Te cuesta poco",
    "te_cuesta_mucho": "Te cuesta mucho",
    "pierdes_dinero": "Pierdes dinero",
    "sin_datos": "Sin datos",
}

MOTIVO_PROMO: dict[str, str] = {
    "sin_cuenta": "No hay una cuenta de hoy para este producto",
    "cuenta_vieja": "La cuenta de este producto tiene más de 48 horas",
    "sin_precio_lista": "Falta el precio de lista",
    "cuenta_desfasada": "La cuenta se calculó con otro precio: hay que volver a calcularla",
    "cruza_299": (
        "El precio con la promoción queda debajo de $299: cambian el envío y el cargo fijo"
    ),
    "hoy_pierde_dinero": "Hoy ya se pierde dinero con este producto",
    "paga_desconocido": "No sabemos quién paga esta promoción",
    "compartido_sin_porcentaje": (
        "La promoción es compartida, pero no dice cuánto pone la plataforma"
    ),
}

ESTADO_OFERTA_PROMO: dict[str, str] = {
    "candidata": "Invitación abierta",
    "pendiente": "Aceptada, por empezar",
    "activa": "Corriendo",
    "terminada": "Terminada",
    "rechazada": "Rechazada",
}

# PROMOCIONES 01 P6: el estado de cada accion pedida a la plataforma.
ESTADO_ACCION_PROMO: dict[str, str] = {
    "pendiente": "Esperando respuesta",
    "aceptada": "Aceptada",
    "rechazada": "Rechazada",
    "enviada_sin_acuse": "Enviada, sin respuesta de la plataforma: la próxima lectura lo confirma",
    "observada_activa": "Corriendo (confirmada)",
    "observada_no_activa": "Ya no corre",
    "terminada_sin_observar": "Terminada sin poder confirmarla",
    "superada": "Superada por otra acción",
}


TIPO_LOTE_PRESUPUESTO: dict[str, str] = {
    "redistribucion": "Reparto entre campañas",
    "cambio_total": "Cambio de total",
    "pacing": "Ajuste de ritmo",
    "reversa": "Reversa",
}

ESTADO_LOTE_PRESUPUESTO: dict[str, str] = {
    "shadow": "Práctica (sin aplicar)",
    "sin_intentos": "Pendiente, sin intentos todavía",
    "invalidado": "Descartado antes de intentar",
    "incierto": "Incierto (hay que revisarlo en Amazon)",
    "rechazado": "Rechazado (hay que intentarlo con datos nuevos)",
    "reconciliado": "Revisado en Amazon: no se aplicó (pendiente de volver a intentar)",
    "compensacion_pendiente": "Compensación pendiente (se aplicó solo una parte)",
    "confirmado": "Confirmado",
    "revertido": "Revertido",
}
