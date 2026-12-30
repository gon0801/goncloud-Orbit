"""MELI FIXES 03, PR D: credenciales, textos y ayudantes comunes (1.6d, 1.6f, 1.6g).

Las escrituras de promociones entran por sus cuatro rutas HTTP reales contra
PostgreSQL de pruebas, con un directorio de secretos sin llaves de plataforma:
ninguna peticion sale a la red.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.reputacion_alertas import evalua_caida_rating, evalua_reclamos_suben, evalua_salud_cuenta
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import cuenta
from tests.test_promociones01_p6_aplicar import _config as _config_meli
from tests.test_promociones01_p6_aplicar import _oferta
from tests.test_promociones01_p7_escritura import _config as _config_amazon
from tests.test_promociones01_p7_escritura import _lista

_RAIZ = Path(__file__).resolve().parents[1]
_TOKEN = "token-pr-d"
_SKU = "9C-IXLT-VNZQ"
_SIN_LLAVE = "No se pudo leer la llave de la plataforma; no se envió nada"

_RUTAS = {
    "meli_aplicar": (
        "/api/promos/meli/aplicar",
        {"promo_ref": "P-MLM1", "externo": "MLM1", "precio": "1100", "actor": "prueba"},
    ),
    "meli_salir": (
        "/api/promos/meli/salir",
        {"promo_ref": "P-MLM1", "externo": "MLM1", "actor": "prueba"},
    ),
    "amazon_aplicar": (
        "/api/promos/amazon_mx/precio-rebajado",
        {"externo": _SKU, "precio": "767.90", "actor": "prueba"},
    ),
    "amazon_salir": (
        "/api/promos/amazon_mx/precio-rebajado/salir",
        {"externo": _SKU, "actor": "prueba"},
    ),
}


@pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")
@pytest.mark.parametrize("caso", sorted(_RUTAS))
def test_sin_credenciales_503_y_ninguna_fila(caso, tmp_path, monkeypatch):
    secretos = tmp_path / "secretos"
    secretos.mkdir()
    (secretos / "api_write_token").write_text(_TOKEN, encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(secretos))
    with db_desde_template("orbit_pr_d_creds", autocommit=True) as (conn, dsn):
        ahora = conn.execute("SELECT now()").fetchone()[0].astimezone(dt.UTC)
        ruta, cuerpo = _RUTAS[caso]
        cuerpo = dict(cuerpo)
        if caso.startswith("meli"):
            _config_meli(conn, "live")
            _oferta(conn)
        else:
            _config_amazon(conn, "live")
            cuenta(
                conn,
                platform="amazon_mx",
                external_id="B0D89WBJCX",
                sku=_SKU,
                # `cuenta` valida el costo 1 h antes y el esquema exige el mismo dia UTC.
                observada_en=ahora - dt.timedelta(hours=1 if ahora.hour == 0 else 0),
                precio="768.90",
            )
            _lista(conn, observed_at=ahora - dt.timedelta(minutes=5))
            if caso == "amazon_aplicar":
                cuerpo["inicio"] = (ahora + dt.timedelta(days=1)).isoformat()
                cuerpo["fin"] = (ahora + dt.timedelta(days=2)).isoformat()
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        cliente = TestClient(app, raise_server_exceptions=False)

        respuesta = cliente.post(ruta, json=cuerpo, headers={"x-orbit-token": _TOKEN})
        filas = conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0]

    assert (respuesta.status_code, filas) == (503, 0), respuesta.text
    assert respuesta.json()["detail"] == _SIN_LLAVE


@pytest.mark.parametrize(
    "alerta",
    [
        evalua_salud_cuenta("4_light_green", "5_green"),
        evalua_salud_cuenta("6_platinum", "5_green"),
        evalua_reclamos_suben(12, 7, 5),
        evalua_caida_rating("meli", "MLM1", 4.5, 4.8),
    ],
    ids=["baja_de_nivel", "nivel_desconocido", "reclamos", "calificacion"],
)
def test_los_avisos_de_reputacion_hablan_en_espanol_llano(alerta):
    assert "->" not in alerta.mensaje
    assert not re.search(r"5_green|4_light_green|\blevel\b|\brating\b", alerta.mensaje), (
        alerta.mensaje
    )


def test_aviso_de_nivel_dice_los_colores():
    mensaje = evalua_salud_cuenta("4_light_green", "5_green").mensaje
    assert mensaje == "La reputación bajó de verde (nivel 5) a verde claro (nivel 4)."


# Formas sin acento o en jerga inventariadas en el plan (2.6f): texto visible.
_PROHIBIDAS = {
    "app/templates/cortes.html": [
        "se negara",
        "se negara tambien",
        " ordenes",
        "Busquedas ajenas",
    ],
    "app/templates/_senal.html": [" ordenes"],
    "app/templates/base.html": ["Ultimo ciclo", "Tema: dia<"],
    "app/templates/promociones.html": ["viaja solo en la cabecera"],
    "app/templates/_precios_goals.html": ["de confirmacion", "No evaluados del dia"],
    "app/static/js/fabrica_vistas.js": ["Varia por publicacion"],
    "app/static/js/precios.js": ["solo vale despues", "la tabla al dia"],
    "app/static/js/settings.js": ["numero entero", "(llego"],
    "app/static/js/tema.js": ['"Tema: " + tema'],
    "app/notifica.py": ["[Orbit] propuesta de campana", "de esta campana", 'f"campana: '],
    "app/precio_avisos_texto.py": ["se movio", 'f"dia: ', "con envio imputado"],
    "app/promos/acciones.py": ["modo apagado: Aplicar solo se abre"],
    "app/promos/libro.py": [
        '"la accion de esta',
        "datar la accion",
        "se esta confirmando",
    ],
}


@pytest.mark.parametrize("archivo", sorted(_PROHIBIDAS))
def test_texto_visible_sin_formas_inventariadas(archivo):
    texto = (_RAIZ / archivo).read_text(encoding="utf-8")
    assert [forma for forma in _PROHIBIDAS[archivo] if forma in texto] == []


def test_ayudantes_comunes_tienen_un_solo_hogar():
    definiciones: dict[str, list[str]] = {}
    nombres = re.compile(
        r"^def (_?texto_precio|_?saneado|_?texto_persistible|permalink_valido|_permalink_seguro)\(",
        re.M,
    )
    for archivo in (_RAIZ / "app").rglob("*.py"):
        for nombre in nombres.findall(archivo.read_text(encoding="utf-8")):
            definiciones.setdefault(nombre.lstrip("_"), []).append(
                archivo.relative_to(_RAIZ).as_posix()
            )
    assert definiciones == {
        "texto_precio": ["app/http_base.py"],
        "saneado": ["app/redaction.py"],
        "texto_persistible": ["app/redaction.py"],
        "permalink_valido": ["app/meli_ads/permalink.py"],
    }


def test_precio_de_escritura_sigue_estricto_en_las_tres_puertas():
    """Caracterizacion: ninguna puerta acepta lo que antes rechazaba."""
    from app.meli import promo_write_client, write_client
    from app.promos import amazon_escritura

    funciones = [
        getattr(m, "texto_precio", None) or m._texto_precio
        for m in (promo_write_client, write_client, amazon_escritura)
    ]
    for f in funciones:
        assert f(Decimal("10")) == "10.00"
        for malo in (
            Decimal("0"),
            Decimal("-1"),
            Decimal("1.001"),
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal(10) ** 10,
            1.5,
            "10",
        ):
            with pytest.raises(ValueError):
                f(malo)


def test_saneado_de_lectura_y_escritura_es_el_estricto(monkeypatch):
    """NUL, secretos, float y tipos raros: la version unica es la de escritura."""
    from app.redaction import register_secret, saneado

    register_secret("secreto-pr-d")

    class Raro:
        def __str__(self) -> str:
            return "raro secreto-pr-d"

    limpio = saneado(
        {"a": "x\x00y secreto-pr-d", "b": [1.5, Decimal("1E+3"), (2,)], "c": Raro(), 1: True}
    )
    assert limpio == {
        "a": "xy ***REDACTED***",
        "b": ["1.5", "1000", [2]],
        "c": "raro ***REDACTED***",
        "1": True,
    }
