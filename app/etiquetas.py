"""Registro unico de etiquetas de pantalla (CLARIDAD 01, H.1).

Cada dominio traduce los codigos internos de un vocabulario a palabras de la
persona que usa Orbit. Hoja de datos PURA sin imports de dominio: la
exhaustividad se verifica en `tests/test_etiquetas.py` y `tests/test_architecture.py`
impide acoplarlo a `app.*` salvo a `etiquetas_comercio`.
Lo usan plantillas, APIs del dashboard y `notifica`.

`etiqueta` nunca devuelve snake_case: un codigo desconocido sale sin guiones
bajos y con mayuscula inicial, y deja un aviso en el log para agregarlo aqui.
"""

from __future__ import annotations

import logging
from typing import Literal

from app import etiquetas_comercio as comercio

logger = logging.getLogger(__name__)

Dominio = Literal[
    "plataforma",
    "motivo_decision",
    "motivo_salud",
    "procedencia",
    "pisa",
    "kind",
    "nivel",
    "propuesta",
    "efecto_rechazo",
    "modo",
    "modo_frase",
    "estado_ciclo",
    "estado_cola",
    "estado_campana",
    "estado_propuesta",
    "tipo_propuesta_meli",
    "estado_propuesta_meli",
    "causa_retencion_meli",
    "estado_aviso",
    "motivo_propuesta_campana",
    "paso_bloqueo",
    "motivo_bloqueo",
    "estado_reporte",
    "clasificacion_inerte",
    "tipo_campana",
    "rol_campana",
    "motivo_hermana",
    "motivo_retiro",
    "ubicacion",
    "estrategia_puja",
    "clase_ajuste",
    "tipo_lote_presupuesto",
    "estado_lote_presupuesto",
    "tipo_target",
    "motivo_precio",
    "estado_precio",
    "estado_cambio_precio",
    "causa_compuerta",
    "insumo_compuerta",
    "motivo_abstencion",
    "motivo_sin_lectura",
    "motivo_indeterminado",
    "motivo_cierre_jev",
    "degradacion_ciclo",
    "motivo_variacion",
    "fuente_ingesta",
    "reporte_ads",
    "fuente_quota",
    "incidente_ingesta",
    "metodo_fx",
    "motivo_contribucion",
    "tipo_alerta",
    "alcance_goal",
    "estado_lote",
    "estado_paso",
    "etiqueta_ads",
    "estado_disponibilidad",
    "estado_oferta_destacada",
    "estado_estimacion",
    "motivo_estimacion",
    "exclusion_estimacion",
    "componente_estimacion",
    "resultado_retiro",
    "resultado_regreso",
    "accion_siembra",
    "bloqueo_siembra",
    "motivo_siembra",
    "motivo_producto",
    "origen_objetivo",
    "recurso_fabrica",
    "objetivo_puja",
    "estado_envio",
    "tipo_envio",
    "motivo_envio",
    "paga_promo",
    "veredicto_promo",
    "motivo_promo",
    "estado_oferta_promo",
    "estado_accion_promo",
]

_SUBIDA_SIN_ECONOMIA = "Subida de puja frenada: las visitas de más no pagaron el gasto extra"
_PAUSA = "Pausa: tuvo clics y gasto sobre el umbral sin vender"
_SIN_EVIDENCIA = "Todavía no hay datos suficientes para estar seguros: sin cambio de puja"
_SIN_PRECIO_CLIC = (
    "Menos de 20 clics desde el último cambio de puja: aún no se sabe cuánto cuesta cada clic"
)

# Detalle del aviso de una cosecha cerrada a medias porque su destino se apago.
COSECHA_APAGADA_BLOQUEO_DUDOSO = (
    "No se envió nada más. El bloqueo de la búsqueda en su grupo de origen pudo crearse:"
    " revísalo en Amazon."
)
COSECHA_APAGADA_SIN_BLOQUEO = (
    "No se envió nada más. Orbit no creó ningún bloqueo de la búsqueda en su grupo de origen."
)
COSECHA_APAGADA_BLOQUEO_AJENO = (
    "No consta que Orbit creara el bloqueo de la búsqueda en su grupo de origen: sigue puesto."
)

MOTIVO_SALUD: dict[str, str] = {
    "sin_goal": "La campaña no tiene meta configurada: Orbit no mueve su puja",
    "goal_disabled": "La meta de la campaña está apagada: Orbit no mueve su puja",
    "goal_mode_off": "La meta está apagada: Orbit no mueve su puja",
    "estado_no_enabled": "La keyword o el producto no está habilitado o no tiene estado",
    "campana_no_enabled": "Campaña no habilitada (pausada, archivada o sin estado)",
    "grupo_no_enabled": "Grupo de anuncios no habilitado (pausado, archivado o sin estado)",
    # TEMPORADA 01: los movimientos planeados de temporada (origen 'temporada'
    # en v_cambio_bid) con su texto para Salud.
    "entra_temporada_baja": "Orbit bajó la puja al empezar la temporada baja",
    "ajusta_temporada_baja": ("Orbit ajustó la puja al cambiar la reducción de la temporada baja"),
    "sale_temporada_baja": "Orbit regresó la puja al terminar la temporada baja",
    # TEMPORADA 01 D: retenidos de la baja, techo de subidas y regreso que espera por tope.
    "temporada_baja": "Estamos en temporada baja: Orbit solo recorta si pierde dinero",
    "techo_de_baja": ("La puja no sube más: tocaría el techo que protege el ahorro de la baja"),
    "regreso_espera_presupuesto": "Su regreso espera: la campaña anda sin presupuesto",
    # TEMPORADA 01 C: la subida rapida y su freno de presupuesto.
    "recupera_nivel": "Orbit recuperó la puja recortada: la evidencia sostiene ese nivel",
    "presupuesto_topado": ("La campaña anda sin presupuesto (o no se sabe): Orbit no sube la puja"),
    "entidad_inerte": "Sin impresiones en 14 días: Orbit no mueve su puja",
    # Lo cuentan la espera tras cualquier cambio aplicado (puja o pausa) y la de
    # una pausa aplicada aunque el dueno la haya revertido (goals.en_cooldown).
    "cooldown_7d": (
        "Orbit ya le aplicó un cambio en Amazon hace menos de 7 días (una puja o una pausa,"
        " aunque después se haya revertido): espera antes de volver a actuar"
    ),
    "veto_pendiente": ("Tiene una propuesta esperando tu revisión: Orbit no la vuelve a decidir"),
    "escalera_off": "El motor de pujas está apagado en todas las plataformas",
    "politica_apagada": "El motor de pujas está apagado en esta plataforma",
    "sin_target": "No se pudo calcular una meta de ACoS: sin cambio de puja",
    "producto_sin_evidencia": (
        "La meta por producto no se evaluó en este ciclo: sin cambio de puja"
    ),
    "bid_en_vuelo": (
        "El último cambio de puja aún no se confirma en Amazon: se decide cuando lo confirme"
    ),
    "esperando_efecto": "Puja cambiada hace poco: espera 7 días para ver su efecto",
    "vigente_por_encima": (
        "La puja actual ya está arriba de la puja a la que regresaría: sin cambio"
    ),
    "vende_dentro_del_margen": "Vende dentro del margen: sin cambio de puja",
    "azar_lo_explica": "La diferencia puede ser suerte: sin cambio de puja",
    "venta_reciente": ("Vendió hace poco y esos días todavía pueden cambiar: sin cambio de puja"),
    "subida_en_espera_de_venta": (
        "Su pausa está en espera por una venta reciente: Orbit no sube la puja mientras tanto"
    ),
    "venta_reciente_protegida": "Iba a pausarse, pero tiene un pedido reciente: la pausa espera",
    "venta_reciente_indeterminada": (
        "Iba a pausarse, pero falta el dato de sus pedidos recientes: la pausa espera"
    ),
    "pausa_producto_pendiente": (
        "La pausa de su producto está en camino: Orbit no sube la puja de lo que va a pausar"
    ),
    "sin_gasto": "Sin gasto: sin cambio de puja",
    "hoja_delgada_sin_dinero_que_mover": "Gasta tan poco que no vale la pena mover la puja",
    "grupo_cumple": "Su grupo de anuncios cumple la meta: sin cambio de puja",
    "sin_evidencia": "Sin datos suficientes en la keyword ni en su grupo: sin cambio",
    "esperando_precio_medido": ("Puja cambiada hace poco: espera a medir cuánto cuesta cada clic"),
    "sin_clics_nuevos": "Sin clics nuevos desde el último cambio de puja",
    "recorte_costo_trafico": "Bajada de puja frenada: perdería demasiadas visitas",
    "subida_sin_trafico": "Subida de puja frenada: no hay visitas para medirla",
    "subida_sin_economia": _SUBIDA_SIN_ECONOMIA,
    "piso_aprendido": ("La bajada llegaría a una puja que ya le hizo daño: sin cambio de puja"),
    "sin_precio": "No se sabe cuánto cuesta cada clic: sin cambio de puja",
    # guardas de plataforma (windows.py; el envelope las persiste como
    # motivo_skip = guarda_<guarda>)
    "guarda_watermark": "Los datos de la plataforma tienen más de 7 días de atraso",
    "guarda_synced_at": "Las campañas no se sincronizan con Amazon desde hace más de 48 horas",
    "guarda_sin_datos": "La plataforma no tiene métricas ni una lectura correcta de sus campañas",
    "pause_umbral": _PAUSA,
    "pause_economica_dato_faltante": ("Pausa por costo detenida: falta un dato para calcularla"),
    "pause_economica_salvada_reciente": "No se pausa: la venta reciente deja el costo en la meta",
    "pause_economica_recuperando_reciente": "No se pausa: con la venta reciente ya cuesta menos",
    "pause_economica_reciente_incompleto": "Pausa detenida: los días recientes no son medibles",
    "pause_economica_no_cruza_madura": "No se pausa: su costo maduro no llega a 3 veces la meta",
    "pause_economica_cortes_incompletos": "Pausa detenida: faltan datos en su ventana madura",
    "espera_reciente_economica": "Su pausa espera a que los días recientes sean medibles",
    "pausa_economica_anomalia_tope": "Pausa por costo frenada: demasiadas en un ciclo",
    "pausa_economica_apagada": "Pausa por costo descartada: la regla se apagó",
    "pause_cortes_incompleto": "Pausa detenida: faltan días en la ventana de la pausa",
    "pause_moneda_agregado_invalida": (
        "Pausa detenida: la moneda de las métricas no es la de la plataforma"
    ),
    "pause_orders_desconocido": "Pausa detenida: no se sabe cuántos pedidos tuvo",
    "pause_clicks_o_cost_desconocidos": "Pausa detenida: no se saben sus clics o su gasto",
    "bids_sin_observaciones": "Sin datos de su puja en la ventana",
    "bids_incompleto": ("Cambio de puja detenido: la ventana tiene menos de 7 días con datos"),
    "bids_moneda_agregado_invalida": (
        "Cambio de puja detenido: la moneda de las métricas no es la de la plataforma"
    ),
    "acos_desconocido": "No se sabe el ACoS: falta el gasto o las ventas",
    "rango_bloquea_ajuste": "La puja mínima o máxima configurada impide el cambio",
    "bid_actual_invalido": "La puja actual no es válida",
    "bid_actual_ausente": "No se sabe la puja actual",
    "bid_moneda_invalida": "La puja tiene una moneda que no es la de la plataforma",
    "sin_banda": "El ACoS está dentro del rango de la meta: sin cambio de puja",
    "delta_bajo_umbral": "El cambio sería menor a 0.01: no se hace",
    "evidencia_insuficiente": _SIN_EVIDENCIA,
    "cpc_post_cambio_insuficiente": _SIN_PRECIO_CLIC,
    "entidad_incompleta": "Faltan días de datos para decidir",
    "asin_like": "La búsqueda es un código de producto: no se bloquea ni se captura",
    "orders_desconocido": "No se sabe cuántos pedidos tuvo la búsqueda",
    "dato_faltante": "Falta un dato de la búsqueda",
    "sin_umbral_negative": ("La búsqueda no llega a los clics o al gasto para bloquearla"),
    "acos_sobre_tope": "El ACoS de la búsqueda pasa el tope para capturarla",
    "harvest_sin_config": "No hay campaña manual configurada para capturar búsquedas",
    "harvest_duplicado": "La búsqueda ya existe como keyword: no se captura otra vez",
    "destino_apagado": "El destino de la cosecha está apagado: la búsqueda no se envía",
    "ya_bloqueado": "La búsqueda ya está bloqueada en su grupo: no se repite",
    "termino_vendio_hace_poco": "La búsqueda vendió hace poco: no se bloquea",
    "termino_venta_sin_medir": (
        "Faltan los pedidos de algún día reciente: la búsqueda no se bloquea todavía"
    ),
    "termino_es_keyword_propia": (
        "La búsqueda es una keyword propia de su grupo de anuncios: no se bloquea ni se captura"
    ),
    "harvest_moneda_incoherente": "Captura detenida: la moneda no cuadra",
    "moneda_incoherente": "La moneda no cuadra",
    "origen_es_destino": (
        "Captura saltada: el grupo de anuncios de origen ya es el destino de la campaña"
    ),
    "sin_destino_de_harvest": (
        "Captura sin destino: falta el grupo exacto, la excepción o el destino en la meta de la"
        " campaña"
    ),
    "destino_inconsistente": (
        "Captura detenida: el destino de la meta de la campaña no coincide con su grupo exacto"
    ),
    "destino_desincronizado": ("Captura descartada: el grupo exacto cambió después de decidir"),
    "migracion_pendiente": (
        "Destino tomado de la meta de la campaña (falta pasarlo a un grupo o a una excepción)"
    ),
}

# `{que}` lo llena `motivo_decision_es` con el sujeto de la fila («La keyword»,
# «El producto objetivo»): la persona tiene que saber que vende o pierde dinero.
MOTIVO_DECISION: dict[str, str] = {
    "pause_umbral": _PAUSA,
    "banda_menos_25": "ACoS 35 % arriba de la meta: baja la puja 25 %",
    "banda_menos_12": "ACoS 15 % arriba de la meta: baja la puja 12 %",
    "banda_menos_25_cero_ventas": (
        "Cero ventas con los clics de una venta y gasto sobre el mínimo: baja la puja 25 %"
    ),
    "banda_mas_15": "ACoS 15 % abajo de la meta: sube la puja 15 %",
    "negative_umbral": "Negativo: la búsqueda tuvo clics y gasto sobre el umbral sin vender",
    "harvest_umbral": (
        "Captura: la búsqueda vende con ACoS bajo el tope y pasa a la campaña manual"
    ),
    "evidencia_insuficiente": _SIN_EVIDENCIA,
    "cpc_post_cambio_insuficiente": _SIN_PRECIO_CLIC,
    "pause_economica": "Pausa por costo: cada venta cuesta más de 3 veces la meta",
    "regreso_por_desplome": ("{que} regresó a su puja anterior: la nueva hizo caer sus visitas"),
    "pierde_dinero": "{que} pierde dinero: baja su puja 12 %",
    "pierde_dinero_fuerte": "{que} pierde mucho dinero: baja su puja 25 %",
    "grupo_sangra_vendedora": (
        "{que} vende, pero su grupo de anuncios pierde dinero: baja su puja 12 %"
    ),
    "bajo_target": "{que} tiene el ACoS por debajo de la meta: sube su puja 15 %",
    "gasto_sin_venta": ("{que} ya gastó lo necesario para decidir y no vendió: baja su puja 12 %"),
    "gasto_sin_venta_doble": (
        "{que} gastó el doble de lo necesario para decidir y no vendió: baja su puja 25 %"
    ),
    "grupo_sangra": ("{que} no vende y su grupo de anuncios pierde dinero: baja su puja 12 %"),
    "subida_sin_economia": (
        "{que}: subida de puja frenada, las visitas de más no pagaron el gasto extra"
    ),
    "producto_sin_ventas": "Pausa del anuncio: el producto no vendió en la ventana de la pausa",
}

PLATAFORMA: dict[str, str] = {
    "amazon_mx": "Amazon MX",
    "amazon_us": "Amazon US",
    "meli": "Mercado Libre",
}

PROCEDENCIA: dict[str, str] = {
    "goal_campana": "Meta de la campaña",
    "goal_plataforma": "Meta de la plataforma",
    "margen_producto": "Meta por producto",
    "margen_familia": "Margen de la familia",
    "margen_plataforma": "Margen de la plataforma",
    "setting_plataforma": "Meta manual de la plataforma",
}

PISA: dict[str, str] = {
    "goal_campana": "manda sobre la meta de otra campaña",
    "goal_plataforma": "manda sobre la meta de la plataforma",
    "margen_producto": "manda sobre la meta por producto",
    "margen_familia": "manda sobre la meta por margen de la familia",
    "margen_plataforma": "manda sobre la meta por margen de la plataforma",
    "setting_plataforma": "manda sobre la meta manual de la plataforma",
}

KIND: dict[str, str] = {
    "bid": "Puja",
    "budget": "Presupuesto",
    "pause": "Pausa",
    "resume": "Reactivación",
    "negative": "Negativo",
    "harvest": "Captura",
    "ubicacion": "Ajuste de ubicación",
}

# Donde se midio la evidencia de una decision de puja (politica.decide).
NIVEL: dict[str, str] = {
    "hoja": "la keyword o el producto",
    "ad_group": "el grupo de anuncios",
}

# Propuestas (CORTES UI 01): pausa por `kind:entidad_kind`; negative y harvest, solo por kind.
PROPUESTA: dict[str, str] = {
    "pause:keyword": "Apagar palabra",
    "pause:product_target": "Apagar segmentación de producto",
    "pause:product_ad": "Pausar anuncio del producto",
    "pause": "Apagar",
    "negative": "Bloquear busqueda",
    "harvest": "Capturar termino que vende",
}

EFECTO_RECHAZO: dict[str, str] = {
    "pause:keyword": "Rechazar: la palabra NO se apagara (seguira gastando)",
    "pause:product_target": (
        "Rechazar: la segmentación de producto NO se apagará (seguirá gastando)"
    ),
    "pause:product_ad": "Rechazar: el anuncio del producto NO se pausará (seguirá gastando)",
    "pause": "Rechazar: NO se apagará (seguirá gastando)",
    "negative": "Rechazar: la busqueda NO se bloqueara",
    "harvest": "Rechazar: la palabra NO se creara",
}

MODO: dict[str, str] = {"off": "Apagado", "shadow": "Práctica", "live": "En vivo"}

# Modo dentro de una frase («la pausa está en práctica»).
MODO_FRASE: dict[str, str] = {"off": "apagada", "shadow": "en práctica", "live": "en vivo"}

ESTADO_CICLO: dict[str, str] = {
    "running": "En curso",
    "done": "Completo",
    "degraded": "Con fallas",
    "skipped": "Saltado",
    "failed": "Falló",
    # Corrida del motor de precios (precio_corrida.estado, CHECK de 0054).
    "abierta": "En curso",
    "cerrada": "Completa",
    "abortada": "Abortada",
}

ESTADO_COLA: dict[str, str] = {
    "pending_veto": "Esperando tu revisión",
    "released": "Lista para aplicarse",
    "vetoed": "Rechazada",
    "applied": "Aplicada",
    "failed": "Falló",
    "discarded": "Descartada",
}

ESTADO_CAMPANA: dict[str, str] = {
    "ENABLED": "Activa",
    "PAUSED": "Pausada",
    "ARCHIVED": "Archivada",
}

ESTADO_PROPUESTA: dict[str, str] = {
    "open": "Abierta",
    "resolved": "Resuelta",
    "dismissed": "Descartada",
    "paused_observed": "Ya pausada",
    "paused_external": "Pausada fuera de Orbit",
}

ESTADO_AVISO: dict[str, str] = {"pending": "Por enviar", "sent": "Enviado"}

# MELI ADS 01 (M5): propuestas de Mercado Libre Ads. Los tipos y estados son el
# vocabulario sellado por los CHECK de `migrations/0106_meli_ads_01.sql`.
TIPO_PROPUESTA_MELI: dict[str, str] = {
    "subir_presupuesto": "Subir presupuesto",
    "pausar_fuga_30d": "Pausar anuncio sin ventas",
    "ajustar_acos_margen": "Revisar ACoS sobre margen",
    "incluir_publicacion": "Activar publicación",
    "mover_campana": "Cambiar de campaña",
    "iniciar_prueba": "Probar publicación sin ventas",
    "terminar_prueba": "Terminar prueba sin ventas",
}

ESTADO_PROPUESTA_MELI: dict[str, str] = {
    "abierta": "Abierta",
    "aplicada_observada": "Aplicada en MeLi",
    "obsoleta": "Ya no aplica",
    "descartada": "Descartada",
}

# Causa de una ganadora detenida en MeLi (`politica._causa_detenida`). Sin la
# palabra tecnica `hold`: la pantalla habla de publicaciones y de stock.
CAUSA_RETENCION_MELI: dict[str, str] = {
    "sin_stock": "Sin stock",
    "publicacion_pausada": "Publicación pausada",
    "publicacion_cerrada": "Publicación cerrada",
    "moderacion": "En revisión de MeLi",
    "hold_revisar_stock": "Detenida en MeLi (revisar stock o publicación)",
}


MOTIVO_PROPUESTA_CAMPANA: dict[str, str] = {
    "exceso_economico": "Gasta mucho más de lo que permite su meta",
    "bajo_limite": "Dentro de su límite",
    "estado_vencido": "Estado de la campaña sin actualizar",
    "campana_no_enabled": "La campaña no está activa",
    "goal_disabled": "Su meta está apagada",
    "ventana_incompleta": "Faltan días en la ventana",
    "ventana_inmadura": "La ventana aún no madura",
    "moneda_invalida": "Moneda que no es la de la plataforma",
    "cost_ausente": "Sin dato de gasto",
    "revenue_ausente": "Sin dato de ventas",
    "target_ausente": "Sin meta",
    "dato_invalido": "Dato inválido",
}

PASO_BLOQUEO: dict[str, str] = {
    "intencion": "Por aplicar",
    "aplicado": "Aplicado",
    "fallido": "No se aplicó",
    "anulado": "No se aplicó",
    "reversa_intencion": "Quitándose",
    "revertido": "Quitado",
    "reversa_fallida": "No se pudo quitar",
    "rechazado": "Rechazado",
    "reanudacion": "Reanudado",
}

MOTIVO_BLOQUEO: dict[str, str] = {
    "por_confirmar": "por confirmar en Amazon",
    "rechazo_amazon": "Amazon lo rechazó",
    "sin_resultado": "Amazon no lo confirmó",
    "sigue_presente": "Amazon todavía lo muestra",
    "senal_cambio": "la señal cambió",
    "ya_bloqueada": "ya estaba bloqueado",
    "motor": "el motor ya lo está cortando",
    "sin_respuesta": "Amazon no respondió",
    "lista_ambiguo": "no se pudo leer la lista de Amazon",
    "lista_truncado": "Amazon no entregó la lista completa",
    "sin_externos": "Orbit no tiene los datos del grupo de anuncios en Amazon",
    "http_400": "Amazon respondió con error",
    "http_401": "Amazon respondió con error",
    "http_403": "Amazon respondió con error",
    "http_404": "Amazon respondió con error",
    "http_409": "Amazon respondió con error",
    "http_422": "Amazon respondió con error",
    "http_429": "Amazon respondió con error",
    "http_500": "Amazon respondió con error",
    "http_502": "Amazon respondió con error",
    "http_503": "Amazon respondió con error",
    "http_504": "Amazon respondió con error",
    "candado": "otro cambio de este término está en curso; vuelve a intentar en un minuto",
    "reconciliacion_pendiente": (
        "Orbit todavía está confirmando en Amazon un cambio anterior de este término;"
        " vuelve a intentar en una hora"
    ),
    "senal_ausente": "esa propuesta ya no existe; recarga la página",
    "no_vive": "ese bloqueo ya no está activo; recarga la página",
}

ESTADO_REPORTE: dict[str, str] = {
    "written": "Escrito",
    "pending": "Pendiente",
    "requested": "Pedido",
    "failed": "Falló",
    "rejected": "Rechazado",
    "global_failed": "Falló en todos los perfiles",
}

CLASIFICACION_INERTE: dict[str, str] = {
    "con_ventas_previas": "Vendió antes",
    "gasto_sin_ventas": "Gastó sin vender",
    "peso_muerto": "Sin gasto ni ventas",
}

TIPO_CAMPANA: dict[str, str] = {
    "exact": "Exacta",
    "phrase": "Frase",
    "broad": "Amplia",
    "automatica": "Automática",
    "product_targeting": "Por producto",
}

ROL_CAMPANA: dict[str, str] = {
    "category_exact": "Exacta de la categoría",
    "category_phrase": "Frase de la categoría",
    "category_broad": "Amplia de la categoría",
    "product_targeting": "Por producto",
    "auto_discovery": "Automática",
}

# Por que una campaña hermana quedo sin el negativo (apply_harvest).
MOTIVO_HERMANA: dict[str, str] = {
    "pt_no_acepta_negative_keyword": "la campaña por producto no acepta negativos de keyword",
    "http_5xx": "Amazon falló de su lado",
    "http_400": "Amazon rechazó el cambio",
    "ack_sin_id": "Amazon respondió sin confirmar",
    "red_ambigua": "falla de red sin respuesta clara",
}

MOTIVO_RETIRO: dict[str, str] = {
    "impulso": "Terminó su impulso",
    "sin_pedidos": "Sin pedidos",
    "subfamilia": "Su subfamilia se retira",
    "producto_sin_ventas": "El producto no vende",
}

UBICACION: dict[str, str] = {
    "arriba_de_busqueda": "Arriba de búsqueda",
    "resto_de_busqueda": "Resto de búsqueda",
    "paginas_de_producto": "Páginas de producto",
    "fuera_de_amazon": "Fuera de Amazon",
}

ESTRATEGIA_PUJA: dict[str, str] = {
    "solo_hacia_abajo": "solo hacia abajo",
    "arriba_y_abajo": "hacia arriba y hacia abajo",
    "fija": "fija",
    "otra": "otra",
}

CLASE_AJUSTE: dict[str, str] = {
    "presupuesto": "el presupuesto",
    "ajuste_ubicacion": "el ajuste de ubicación",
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

TIPO_TARGET: dict[str, str] = {
    "ASIN_SAME_AS": "mismo ASIN",
    "ASIN_ACCESSORY_RELATED": "accesorio",
    "ASIN_SUBSTITUTE_RELATED": "sustituto",
    "ASIN_ACCESSORY": "accesorio",
    "ASIN_BRAND_SAME_AS": "misma marca",
    "ASIN_CATEGORY_SAME_AS": "misma categoría",
    "ASIN_EXPANDED_FROM": "expandido de",
    "ASIN_AGE_RANGE_SAME_AS": "misma edad",
    "ASIN_GENRE_SAME_AS": "mismo genero",
    "ASIN_IS_PRIME_SHIPPING_ELIGIBLE": "Prime",
    "ASIN_PRICE_LESS_THAN": "precio menor a",
    "ASIN_PRICE_GREATER_THAN": "precio mayor a",
    "ASIN_PRICE_BETWEEN": "precio entre",
    "ASIN_REVIEW_RATING_LESS_THAN": "calificación menor a",
    "ASIN_REVIEW_RATING_GREATER_THAN": "calificación mayor a",
    "ASIN_REVIEW_RATING_BETWEEN": "calificación entre",
    "QUERY_BROAD_REL_MATCHES": "búsqueda amplia",
    "QUERY_HIGH_REL_MATCHES": "búsqueda cercana",
}

MOTIVO_ABSTENCION: dict[str, str] = {
    "sin_margen": "sin margen medido en la ventana",
    "cobertura_baja": "cobertura de costos bajo el mínimo",
    "ventana_corta": "pocos días con venta en la ventana",
    "sin_fraccion": "sin la fracción del margen configurada para la plataforma",
    "ledger_rancio": "las ventas del libro llevan más de 3 días sin actualizarse",
    "sin_familia": "keyword sin familia etiquetada (no se usa el margen de la familia)",
}

MOTIVO_SIN_LECTURA: dict[str, str] = {
    "dato_de_venta_faltante": "falta un dato de venta",
    "sin_observaciones": "sin observaciones",
    "jev_sin_veredicto": "Jev no concluyó",
    "jev_no_evaluada": "Jev no la evaluó",
}

# Por que Jev no concluyo sobre una busqueda (jev_ads.MotivoIndeterminado; el
# registro no importa modulos jev_*, candado de tests/test_architecture.py).
MOTIVO_INDETERMINADO: dict[str, str] = {
    "ficha_ausente": "falta la ficha del producto",
    "juicio_ausente": "falta el juicio",
    "juicio_insuficiente": "juicio insuficiente",
    "universo_desconocido": "no se sabe qué productos anuncia el grupo",
    "universo_vacio": "el grupo no anuncia productos",
    "fallo_proveedor": "falló el proveedor",
    "texto_no_aplica": "el texto no aplica",
    "no_anunciado": "producto no anunciado",
    "missing_state": "falta el estado",
}

# Como cerro la ultima corrida de Jev (jev_senales.MotivoCierre).
MOTIVO_CIERRE_JEV: dict[str, str] = {
    "apagado": "apagado",
    "ocupado": "otra corrida en curso",
    "completa": "completa",
    "tope": "llegó al tope diario",
    "proveedor_caido": "el proveedor no respondió",
    "sin_api_key": "sin llave del proveedor",
}

# Marca del ciclo en vivo que corrio en practica (notes.degradacion_live; goals.resuelve_modo).
DEGRADACION_CICLO: dict[str, str] = {
    "live degradado a shadow: sin modulo apply en PR1": (
        "Se pidió el modo en vivo, pero el ciclo corrió en práctica"
    ),
}

# Por que una variacion del Resumen no se calcula (dashboard_resumen).
MOTIVO_VARIACION: dict[str, str] = {
    "cobertura_desconocida": "cobertura desconocida en alguno de los periodos",
    "cobertura_distinta": "Los dos periodos no tienen los mismos días con datos",
    "cobertura_incompleta": "cobertura incompleta en alguno de los periodos",
    "dinero_no_alineado": "gasto y ventas no cubren los mismos días",
}

FUENTE_INGESTA: dict[str, str] = {
    "amazon_ads_reports_v3": "Reportes de Amazon Ads",
    "search_terms": "Búsquedas de los compradores",
    "spapi_pricing": "Precios de Amazon",
    "spapi_catalog": "Catálogo de Amazon",
    "spapi_orders": "Pedidos de Amazon",
    "spapi_inventory": "Inventario de Amazon",
    "spapi_finances": "Finanzas de Amazon",
    "spapi_listings": "Publicaciones de Amazon",
    "spapi_fees": "Comisiones de Amazon",
    "spapi_inventario": "Inventario de Amazon",
    "envios_meli": "Envíos de Mercado Libre",
    "meli_ads_detalle": "Publicidad de Mercado Libre",
    "meli_ads_backfill": "Publicidad de Mercado Libre (histórico)",
    "promos_meli": "Promociones de Mercado Libre",
    "promos_amazon_mx": "Promociones de Amazon México",
    "promos_amazon_us": "Promociones de Amazon Estados Unidos",
}

REPORTE_ADS: dict[str, str] = {
    "campanas": "Campañas",
    "keywords": "Keywords",
    "targets": "Productos objetivo",
    "search_terms": "Búsquedas",
    "productos": "Productos anunciados",
}

FUENTE_QUOTA: dict[str, str] = {
    "fila_del_dia": "Contado hoy",
    "config_vigente": "Tope de la configuración",
    "sin_clave": "Sin tope configurado: no se aplica nada",
    "config_rota": "Configuración ilegible: revisar",
}

INCIDENTE_INGESTA: dict[str, str] = {
    "fallo": "falló",
    "atraso": "atrasada",
    "recuperacion": "recuperada",
}

METODO_FX: dict[str, str] = {
    "exact": "del día",
    "nearest_prior": "del último día con dato",
}

MOTIVO_CONTRIBUCION: dict[str, str] = {
    "kind_fuera": "tipo de anuncio que no entra al cálculo",
    "sin_padre": "sin campaña a la que sumar",
    "serie_incompleta": "faltan días de datos",
    "catalogo_parcial": "falta el costo o el precio de algún producto",
    "sin_precio": "sin precio",
    "sin_mezcla_ledger": "todavía no hay ventas registradas de ese producto",
    "sin_fx": "sin tipo de cambio",
}

# Contribucion (VENTAS 01 C.1): una sola copia para pantalla, API y Telegram.
ETIQUETA_CONTRIBUCION = "Antes de comisiones, envío e impuestos. Solo informa; el motor no la usa"
PRECIO_MIN_MULTILISTING = "Se usó el precio más bajo porque el producto tiene varias publicaciones"
CLASES_CONTRIBUCION: dict[str, str] = {
    "pos": "Deja dinero antes de comisiones",
    "cruza": "Puede ganar o perder",
    "neg": "Pierde dinero",
    "sin": "Sin dato",
}

TIPO_ALERTA: dict[str, str] = {
    "resena_1": "Reseña de 1 estrella",
    "rating_bajo": "Calificación baja",
    "caida_rating": "Caída de calificación",
    "reclamos_suben": "Suben los reclamos",
    "salud_cuenta": "Salud de la cuenta",
}

ALCANCE_GOAL: dict[str, str] = {
    "campaign": "Campaña",
    "platform": "Plataforma",
}

# Lote de la fabrica (fabrica_lote.estado, CHECK de 0018 y 0065).
ESTADO_LOTE: dict[str, str] = {
    "planeado": "Pendiente de verificación",
    "applied": "Creado y registrado",
    "failed": "Interrumpido",
    "pausado": "Pausado",
    "desarmado": "Pausado",
}

# Que crea cada paso de un lote (fabrica_lote_paso.recurso, CHECK de 0018).
RECURSO_FABRICA: dict[str, str] = {
    "campaign": "Campaña",
    "ad_group": "Grupo de anuncios",
    "product_ad": "Anuncio de producto",
    "keyword": "Keyword",
    "target": "Producto objetivo",
    "negative_keyword": "Keyword negativa",
}

# A que se le sugiere la puja (fabrica_plan.EXPRESION_BID_POR_ROL y EXPRESIONES_AUTO).
OBJETIVO_PUJA: dict[str, str] = {
    "KEYWORD_EXACT_MATCH": "Keyword exacta",
    "KEYWORD_PHRASE_MATCH": "Keyword de frase",
    "KEYWORD_BROAD_MATCH": "Keyword amplia",
    "PAT_ASIN": "Producto (ASIN)",
    "CLOSE_MATCH": "Búsquedas muy parecidas",
    "LOOSE_MATCH": "Búsquedas parecidas",
    "SUBSTITUTES": "Productos sustitutos",
    "COMPLEMENTS": "Productos complementarios",
}

# Paso de un lote (fabrica_paso.estado, CHECK de 0018).
ESTADO_PASO: dict[str, str] = {"planeado": "Pendiente", "applied": "Verificado", "failed": "Falló"}

ETIQUETA_ADS: dict[str, str] = {
    "sin_datos": "Sin datos",
    "gasto_sin_ventas": "Gasto sin ventas",
    "dentro_del_objetivo": "Dentro del objetivo",
    "por_encima_del_objetivo": "Por encima del objetivo",
}

# De donde sale el objetivo de ACoS de un grupo de la fabrica y la cabeza de su
# procedencia (fabrica_plan.target_del_grupo; tools/fabrica_campanas).
ORIGEN_OBJETIVO: dict[str, str] = {
    "margen_medido": "Margen medido",
    "manual_lanzamiento": "Manual de lanzamiento",
    "manual_lanzamiento confirmado": "Manual de lanzamiento, confirmado",
    "margen_minimo_grupo": "Margen más bajo del grupo",
}

ETIQUETAS: dict[Dominio, dict[str, str]] = {
    "plataforma": PLATAFORMA,
    "motivo_decision": MOTIVO_DECISION,
    "motivo_salud": MOTIVO_SALUD,
    "procedencia": PROCEDENCIA,
    "pisa": PISA,
    "kind": KIND,
    "nivel": NIVEL,
    "propuesta": PROPUESTA,
    "efecto_rechazo": EFECTO_RECHAZO,
    "modo": MODO,
    "modo_frase": MODO_FRASE,
    "estado_ciclo": ESTADO_CICLO,
    "estado_cola": ESTADO_COLA,
    "estado_campana": ESTADO_CAMPANA,
    "estado_propuesta": ESTADO_PROPUESTA,
    "tipo_propuesta_meli": TIPO_PROPUESTA_MELI,
    "estado_propuesta_meli": ESTADO_PROPUESTA_MELI,
    "causa_retencion_meli": CAUSA_RETENCION_MELI,
    "estado_aviso": ESTADO_AVISO,
    "motivo_propuesta_campana": MOTIVO_PROPUESTA_CAMPANA,
    "paso_bloqueo": PASO_BLOQUEO,
    "motivo_bloqueo": MOTIVO_BLOQUEO,
    "estado_reporte": ESTADO_REPORTE,
    "clasificacion_inerte": CLASIFICACION_INERTE,
    "tipo_campana": TIPO_CAMPANA,
    "rol_campana": ROL_CAMPANA,
    "motivo_hermana": MOTIVO_HERMANA,
    "motivo_retiro": MOTIVO_RETIRO,
    "ubicacion": UBICACION,
    "estrategia_puja": ESTRATEGIA_PUJA,
    "clase_ajuste": CLASE_AJUSTE,
    "tipo_lote_presupuesto": TIPO_LOTE_PRESUPUESTO,
    "estado_lote_presupuesto": ESTADO_LOTE_PRESUPUESTO,
    "tipo_target": TIPO_TARGET,
    "motivo_precio": comercio.MOTIVO_PRECIO,
    "estado_precio": comercio.ESTADO_PRECIO,
    "estado_cambio_precio": comercio.ESTADO_CAMBIO_PRECIO,
    "causa_compuerta": comercio.CAUSA_COMPUERTA,
    "insumo_compuerta": comercio.INSUMO_COMPUERTA,
    "motivo_abstencion": MOTIVO_ABSTENCION,
    "motivo_sin_lectura": MOTIVO_SIN_LECTURA,
    "motivo_indeterminado": MOTIVO_INDETERMINADO,
    "motivo_cierre_jev": MOTIVO_CIERRE_JEV,
    "degradacion_ciclo": DEGRADACION_CICLO,
    "motivo_variacion": MOTIVO_VARIACION,
    "fuente_ingesta": FUENTE_INGESTA,
    "reporte_ads": REPORTE_ADS,
    "fuente_quota": FUENTE_QUOTA,
    "incidente_ingesta": INCIDENTE_INGESTA,
    "metodo_fx": METODO_FX,
    "motivo_contribucion": MOTIVO_CONTRIBUCION,
    "tipo_alerta": TIPO_ALERTA,
    "alcance_goal": ALCANCE_GOAL,
    "estado_lote": ESTADO_LOTE,
    "estado_paso": ESTADO_PASO,
    "etiqueta_ads": ETIQUETA_ADS,
    "estado_disponibilidad": comercio.ESTADO_DISPONIBILIDAD,
    "estado_oferta_destacada": comercio.ESTADO_OFERTA_DESTACADA,
    "estado_estimacion": comercio.ESTADO_ESTIMACION,
    "motivo_estimacion": comercio.MOTIVO_ESTIMACION,
    "exclusion_estimacion": comercio.EXCLUSION_ESTIMACION,
    "componente_estimacion": comercio.COMPONENTE_ESTIMACION,
    "resultado_retiro": comercio.RESULTADO_RETIRO,
    "resultado_regreso": comercio.RESULTADO_REGRESO,
    "accion_siembra": comercio.ACCION_SIEMBRA,
    "bloqueo_siembra": comercio.BLOQUEO_SIEMBRA,
    "motivo_siembra": comercio.MOTIVO_SIEMBRA,
    "motivo_producto": comercio.MOTIVO_PRODUCTO,
    "origen_objetivo": ORIGEN_OBJETIVO,
    "recurso_fabrica": RECURSO_FABRICA,
    "objetivo_puja": OBJETIVO_PUJA,
    "estado_envio": comercio.ESTADO_ENVIO,
    "tipo_envio": comercio.TIPO_ENVIO,
    "motivo_envio": comercio.MOTIVO_ENVIO,
    "paga_promo": comercio.PAGA_PROMO,
    "veredicto_promo": comercio.VEREDICTO_PROMO,
    "motivo_promo": comercio.MOTIVO_PROMO,
    "estado_oferta_promo": comercio.ESTADO_OFERTA_PROMO,
    "estado_accion_promo": comercio.ESTADO_ACCION_PROMO,
}


# `fee_error:<codigo>` trae el codigo de error del proveedor, no un motivo del
# vocabulario: va entre parentesis tal cual (sin guiones bajos).
_SUFIJO_LIBRE = {("motivo_precio", "fee_error")}


def registro_navegador() -> dict:
    """El registro y la regla del sufijo libre para `Orbit.etiqueta`
    (app/static/js/formato.js): el navegador traduce con los mismos textos."""
    return {"etiquetas": ETIQUETAS, "sufijo_libre": sorted(_SUFIJO_LIBRE)}


def _humaniza(codigo: str) -> str:
    texto = codigo.replace("_", " ").strip()
    return texto[:1].upper() + texto[1:]


def etiqueta(codigo: str | None, dominio: Dominio) -> str:
    """Codigo a texto de pantalla. `a:b` sin entrada propia se traduce por
    partes; desconocido sale humanizado y deja un aviso en el log."""
    if codigo is None or codigo == "":
        return "—"
    tabla = ETIQUETAS[dominio]
    texto = tabla.get(codigo)
    if texto is not None:
        return texto
    base, sep, sub = codigo.partition(":")
    if sep and (dominio, base) in _SUFIJO_LIBRE:
        return f"{tabla[base]} ({_humaniza(sub).lower()})"
    if sep:
        return f"{etiqueta(base.strip(), dominio)}: {etiqueta(sub.strip(), dominio)}"
    logger.warning("etiqueta sin texto: dominio=%s codigo=%s", dominio, codigo)
    return _humaniza(codigo)


# Sujeto de los motivos con {que}: la persona tiene que saber que vende o pierde dinero.
SUJETO_POR_ENTIDAD: dict[str, str] = {
    "keyword": "La keyword",
    "product_target": "El producto objetivo",
    "product_ad": "El anuncio del producto",
    "ad_group": "El grupo de anuncios",
    "campaign": "La campaña",
}


def motivo_decision_es(motivo: str | None, entidad_kind: str | None) -> str | None:
    """Motivo de una decision de puja: los de decision y, por union, los de
    /salud que el feed tambien muestra (abstenciones). None queda None."""
    if motivo is None:
        return None
    if motivo in MOTIVO_DECISION:
        texto = MOTIVO_DECISION[motivo]
    else:
        texto = etiqueta(motivo, "motivo_salud")
    return texto.replace("{que}", SUJETO_POR_ENTIDAD.get(entidad_kind or "", "Este elemento"))
