"""Candados de arquitectura (plan guardrails-01, tasks 1.2 y 1.3).

La muerte del sistema viejo fue el monolito (62 modulos / 206 flags / 147
jobs para 3 decisiones — Traspaso 2). Estos tests convierten las defensas en
invariantes ejecutables:

1. FRONTERAS DE IMPORTS: el motor (`app/optimizer/`) es PURO — jamas importa
   IO (`httpx`, `psycopg`, `app.ads`, `app.db`) en runtime. Unica excepcion
   declarada: `windows.py`, la puerta de datos (puede `psycopg`/`app.db`;
   jamas `httpx`/`app.ads`). Imports bajo `if TYPE_CHECKING:` se permiten:
   son anotaciones, no acoplamiento de runtime.
2. PRESUPUESTO DE TAMANO: ningun modulo de `app/` pasa de 900 lineas salvo
   entrada en la allowlist CON razon escrita. Crecer la allowlist exige
   editar este archivo = decision visible en diff y review, jamas deriva
   silenciosa. La allowlist es auto-limpiante: si un modulo listado baja del
   umbral, el test exige sacarlo.

Regla anti-Goodhart (sellada en el plan): cuando un candado dispare, las
salidas validas son simplificar de verdad o allowlist/noqa con razon escrita
que pasa por review — PROHIBIDO partir un modulo coherente en pedazos
incoherentes solo para esquivar el numero.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.util_fs import hacer_ilegible, hacer_legible

RAIZ = Path(__file__).resolve().parent.parent
APP = RAIZ / "app"
TOOLS = RAIZ / "tools"
OPTIMIZER = APP / "optimizer"

# El motor no habla con el mundo: ni red, ni base, ni la capa de ingesta.
# El marker de import relativo nivel >= 2 va en AMBAS listas: desde
# app/optimizer, ".." alcanza app y un alias ads/db escaparia del candado.
PROHIBIDOS_MOTOR = ("httpx", "psycopg", "app.ads", "app.db", "<import-relativo-nivel-2>")
# La puerta de datos (windows.py) si lee la base; la API de Amazon jamas.
PROHIBIDOS_PUERTA = ("httpx", "app.ads", "<import-relativo-nivel-2>")

MAX_LINEAS_MODULO = 900
# path relativo (posix) -> razon escrita. Sacar una entrada exige que el
# modulo haya bajado del umbral; agregarla exige razon y review.
ALLOWLIST_TAMANO = {
    "app/etiquetas.py": (
        "CLARIDAD 01 H/I: registro unico de etiquetas de pantalla. Es dato "
        "(un dict por vocabulario, con las constantes del modulo dueno como "
        "claves), no logica; las comprobaciones de vocabulario cerrado al "
        "importar y el registro que viaja al navegador (formato.js) recorren "
        "el registro entero. Partirlo por dominio volveria a los diccionarios "
        "sueltos que H borro — no se parte por partir"
    ),
    "app/api_write.py": (
        "MELI ADS 01 M4: la superficie de ESCRITURA del optimizador ya era un "
        "solo modulo (auth `exige_token` + `ORBIT_DSN_ADMIN` + un endpoint por "
        "accion del dueno). El descarte de una propuesta de MeLi Ads es otra "
        "accion del dueno y comparte exactamente esa ceremonia; un router "
        "aparte duplicaria el guard de token y abriria una segunda superficie "
        "de escritura (regla 1)"
    ),
}

# Fase 3.5 (ratchet solo-a-la-baja): techo de lineas por modulo allowlisted.
# Un monolito historico puede adelgazar (y al bajar <= 900 sale de la allowlist),
# pero NUNCA crecer silenciosamente sin justificar el techo en review.
ALLOWLIST_TAMANO_TECHO: dict[str, int] = {
    # TEMPORADA 01 B: los tres textos de Salud de los motivos de temporada.
    # ENVIOS 01: tres vocabularios de la pantalla /envios (estado, tipo
    # logistico y motivo de atencion) y la fuente `envios_meli`; despues el
    # AUTO-04: el kind de cuota
    # `ubicacion` que muestra Salud (una linea).
    # P03: ocho etiquetas de la pausa economica v2 (cinco motivos, espera,
    # cortacircuito y descarte), una linea cada una: +8 exacto sobre 1059.
    # P09 (ORBIT 19): vocabulario estado_oferta_destacada (5 estados + registro
    # + DOMINIOS_JS): +10 exacto sobre 1067.
    # MELI ADS 01 M5: tres vocabularios humanos de la pantalla /cortes
    # (tipo_propuesta_meli, estado_propuesta_meli, causa_retencion_meli) y las
    # dos fuentes `meli_ads_detalle`/`meli_ads_backfill` en FUENTE_INGESTA:
    # +35 exacto sobre 1077.
    # MELI CAMPANAS 01: tres tipos nuevos en tipo_propuesta_meli
    # (mover_campana, iniciar_prueba y terminar_prueba): +3 exacto sobre 1112.
    # PROMOCIONES 01 P2: motivo `en_promocion` en motivo_precio: +1 exacto
    # sobre 1115.
    # PROMOCIONES 01 P3: las tres fuentes de ingesta de promociones
    # (promos_meli, promos_amazon_mx y promos_amazon_us) en FUENTE_INGESTA:
    # +3 exacto sobre 1116 (1119 con las dos entradas de la Ola 2).
    # PROMOCIONES 01 P5: cuatro vocabularios de la pantalla /promociones
    # (paga_promo, veredicto_promo, motivo_promo y estado_oferta_promo):
    # +47 exacto sobre 1119.
    # PROMOCIONES 01 P6: el vocabulario estado_accion_promo (8 estados, su
    # registro y la entrada del dominio): +14 exacto sobre 1166.
    # Seis arreglos del motor: textos de los saltos nuevos de /salud
    # (busquedas que vendieron, ya bloqueadas y destino apagado), sobre 1180.
    "app/etiquetas.py": 1195,
    # MELI ADS 01 M4: superficie de escritura y escritor unico de config.
    "app/api_write.py": 912,
}


def _es_bloque_type_checking(nodo: ast.stmt) -> bool:
    """`if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` (solo tipos, no runtime)."""
    if not isinstance(nodo, ast.If):
        return False
    test = nodo.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _nodos_runtime(arbol: ast.AST):
    """Nodos del arbol salvo subarboles `if TYPE_CHECKING:` (r6-C4)."""
    if _es_bloque_type_checking(arbol):
        return
    yield arbol
    for hijo in ast.iter_child_nodes(arbol):
        yield from _nodos_runtime(hijo)


def _imports_runtime(path: Path) -> set[str]:
    """Imports de un modulo EXCLUYENDO los bloques `if TYPE_CHECKING:`.

    Un import solo-para-tipos no acopla runtime: la frontera que este candado
    protege es la de EJECUCION (IO real), no la de anotaciones.
    """
    arbol = ast.parse(path.read_text(encoding="utf-8"))

    encontrados: set[str] = set()

    def _visitar(nodos: list) -> None:
        # Imports dentro de funciones/clases tambien cuentan (IO diferido
        # sigue siendo IO); solo los subarboles TYPE_CHECKING quedan fuera.
        for nodo in nodos:
            if _es_bloque_type_checking(nodo):
                continue
            if isinstance(nodo, ast.Import):
                encontrados.update(alias.name for alias in nodo.names)
            elif isinstance(nodo, ast.ImportFrom):
                if nodo.module and nodo.level == 0:
                    encontrados.add(nodo.module)
                    # "from app import ads" importa app.ads: registrar el
                    # modulo EFECTIVO de cada alias, no solo el contenedor
                    # (hallazgo CodeRabbit: sin esto el import pasaba el
                    # candado porque solo se registraba "app").
                    encontrados.update(f"{nodo.module}.{alias.name}" for alias in nodo.names)
                elif nodo.level >= 2:
                    # ".." desde app/optimizer/<modulo> alcanza app: un alias
                    # ads/db escaparia por la puerta relativa. El detector no
                    # sabe la profundidad del paquete, asi que nivel >= 2 se
                    # marca ENTERO: el motor usa imports absolutos.
                    encontrados.add("<import-relativo-nivel-2>")
            else:
                _visitar(list(ast.iter_child_nodes(nodo)))

    _visitar(arbol.body)
    return encontrados


def _violaciones(imports: set[str], prohibidos: tuple[str, ...]) -> list[str]:
    return sorted(i for i in imports if any(i == p or i.startswith(p + ".") for p in prohibidos))


def test_motor_puro_sin_io():
    """Ningun modulo del motor (salvo windows.py) importa IO en runtime.
    rglob: un subpaquete app/optimizer/<sub>/x.py con IO tambien es una fuga
    (hallazgo CodeRabbit: glob solo miraba el nivel raiz)."""
    modulos = [
        p
        for p in OPTIMIZER.rglob("*.py")
        if p.relative_to(OPTIMIZER).as_posix() not in ("windows.py", "__init__.py")
    ]
    assert modulos, "no se encontro el motor: ¿se movio app/optimizer/?"
    fugas = {
        p.relative_to(OPTIMIZER).as_posix(): v
        for p in modulos
        if (v := _violaciones(_imports_runtime(p), PROHIBIDOS_MOTOR))
    }
    assert not fugas, (
        f"el motor debe ser PURO (regla 1 de la autopsia); imports de IO encontrados: {fugas}"
    )


def test_detector_caza_import_desde_contenedor_y_relativos(tmp_path):
    """Regresion del hallazgo CodeRabbit: "from app import ads" solo
    registraba "app" (el contenedor) y pasaba el candado; el import
    relativo de nivel >= 2 (que desde app/optimizer alcanza app) tampoco
    tenia marca. Ambos deben quedar registrados."""
    fuga = tmp_path / "fuga.py"
    fuga.write_text(
        "from app import ads\nfrom .. import db\nimport httpx\n",
        encoding="utf-8",
    )
    imp = _imports_runtime(fuga)
    assert "app.ads" in imp, "from app import ads debe registrar app.ads"
    assert "<import-relativo-nivel-2>" in imp, "from .. import db debe quedar marcado"
    assert "httpx" in imp
    viol = _violaciones(imp, PROHIBIDOS_MOTOR)
    assert "app.ads" in viol and "<import-relativo-nivel-2>" in viol and "httpx" in viol


def test_detector_type_checking_excluido_y_from_normal(tmp_path):
    """La cara complementaria: lo legitimo no se marca. TYPE_CHECKING sigue
    excluido (anotacion, no runtime) y un "from app.optimizer import bid"
    registra el contenedor y el modulo efectivo SIN disparar el candado."""
    sano = tmp_path / "sano.py"
    sano.write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import psycopg\n"
        "from app.optimizer import bid\n",
        encoding="utf-8",
    )
    imp = _imports_runtime(sano)
    assert "psycopg" not in imp
    assert "app.optimizer" in imp
    assert "app.optimizer.bid" in imp
    assert _violaciones(imp, PROHIBIDOS_MOTOR) == []


def test_frontera_recorre_subpaquetes(tmp_path, monkeypatch):
    """Regresion del hallazgo CodeRabbit: un subpaquete anidado con IO debe
    DISPARAR el candado (antes glob("*.py") no lo veia)."""
    import pytest

    (tmp_path / "windows.py").write_text("", encoding="utf-8")
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "fuga.py").write_text("import httpx\n", encoding="utf-8")
    monkeypatch.setattr("test_architecture.OPTIMIZER", tmp_path)
    with pytest.raises(AssertionError, match="sub/fuga.py"):
        test_motor_puro_sin_io()


def test_puerta_de_datos_sin_api_de_amazon():
    """windows.py puede leer la base (es la puerta), pero JAMAS la API/ingesta."""
    fugas = _violaciones(_imports_runtime(OPTIMIZER / "windows.py"), PROHIBIDOS_PUERTA)
    assert not fugas, f"la puerta de datos no habla con Amazon ni la ingesta: {fugas}"


def test_structure_plan_sin_io_en_runtime():
    """structure_plan es planificacion pura: sin httpx/psycopg/cliente Ads.

    ESTRUCTURA 01 (cross-review): un import runtime de structure_api
    arrastraba AdsClient -> httpx. EstructuraAds solo es anotacion.
    """
    plan = APP / "ads" / "structure_plan.py"
    imp = _imports_runtime(plan)
    prohibidos = ("httpx", "psycopg", "app.ads.client", "app.ads.structure_api", "app.db")
    fugas = sorted(p for p in prohibidos if p in imp)
    assert not fugas, f"structure_plan arrastra IO en runtime: {fugas} (imports={sorted(imp)})"


# ORBIT 04 decision 9 (r2 codex 5): quien puede importar el cliente de
# ESCRITURA de Amazon Ads. Importadores reales: apply (aplicador),
# archivar (escritor del retiro y del impulso) y bloqueo_dueno_efecto.
# Crecer la allowlist exige editar este archivo = decision visible en diff
# y review, jamas derivacion silenciosa (mismo trato que ALLOWLIST_TAMANO).
PERMITIDOS_IMPORTAR_ADS_WRITE = {
    "app/apply.py": (
        "aplicador del modulo APPLY (fase 2.x): el dueno legitimo del "
        "cliente de escritura, que re-resuelve la escalera POR DECISION "
        "antes de construirlo"
    ),
    "app/ads/archivar.py": (
        "construye el escritor del retiro y del impulso: no lee decision ni "
        "apply_queue y concentra las operaciones de product ads para que el "
        "importador de app.ads.write siga siendo uno por camino"
    ),
    "app/bloqueo_dueno_efecto.py": (
        "accion del dueno, no decision del motor (JEV ADS 03): resuelve el "
        "modo igual que aplica_ajuste_campana y no consume la quota negative. "
        "El CLI importa tarde y queda fuera: el importador sigue siendo uno "
        "por camino"
    ),
    "app/fabrica_motor.py": (
        "ARREGLOS 05 D: el motor de la fabrica creaba con `httpx.Client` y su "
        "propio token LWA fuera del guard; ahora sus creaciones y el PUT de "
        "estado de campana salen por el cliente protegido. Conserva su "
        "ceremonia y su ledger `fabrica_lote_paso`; el CLI y la API no tocan "
        "el cliente"
    ),
    "app/ads/archivar_inertes.py": (
        "ARREGLOS 05 D: el archivo manual, la reposicion y su reversa tenian "
        "su propio `_post` con perfil y token a mano; ahora traducen su "
        "payload durable al cliente protegido. El protocolo de la reposicion "
        "(bloque C) sigue en app/ads/reposicion.py"
    ),
}


def test_imports_del_cliente_de_escritura_acotados():
    """Nadie fuera de la allowlist de arriba importa
    `app.ads.write` en runtime. El write client es la unica superficie que
    escribe en Amazon: colgarlo de otro modulo (una API, un job suelto)
    seria un segundo dueno de la mutacion. Imports bajo TYPE_CHECKING no
    cuentan: anotaciones, no construccion."""
    importadores: set[str] = set()
    for raiz in (APP, RAIZ / "tools"):
        for p in raiz.rglob("*.py"):
            if "app.ads.write" in _imports_runtime(p):
                importadores.add(p.relative_to(RAIZ).as_posix())

    ilegales = importadores - set(PERMITIDOS_IMPORTAR_ADS_WRITE)
    assert not ilegales, (
        f"modulos que importan app.ads.write sin estar en la allowlist "
        f"(decision 9 sellada; sumar entrada SOLO con decision del dueno): {sorted(ilegales)}"
    )
    for rel, razon in PERMITIDOS_IMPORTAR_ADS_WRITE.items():
        assert razon.strip(), f"entrada de allowlist sin razon escrita: {rel}"


def test_presupuesto_de_tamano_por_modulo():
    """Ningun .py de app/ pasa de 900 lineas salvo allowlist con razon."""
    excedidos = {}
    for p in APP.rglob("*.py"):
        rel = p.relative_to(RAIZ).as_posix()
        lineas = len(p.read_text(encoding="utf-8").splitlines())
        if lineas > MAX_LINEAS_MODULO and rel not in ALLOWLIST_TAMANO:
            excedidos[rel] = lineas
    assert not excedidos, (
        f"modulos sobre el presupuesto de {MAX_LINEAS_MODULO} lineas sin "
        f"entrada en la allowlist (agregar entrada CON razon o partir el "
        f"modulo — jamas partir por partir): {excedidos}"
    )


def test_allowlist_de_tamano_auto_limpiante():
    """Cada entrada de la allowlist debe (a) existir y (b) seguir excedida:
    si un modulo bajo del umbral, su entrada sobra y hay que sacarla."""
    for rel, razon in ALLOWLIST_TAMANO.items():
        p = RAIZ / rel
        assert p.is_file(), f"allowlist apunta a un modulo inexistente: {rel}"
        assert razon.strip(), f"entrada de allowlist sin razon escrita: {rel}"
        lineas = len(p.read_text(encoding="utf-8").splitlines())
        assert lineas > MAX_LINEAS_MODULO, (
            f"{rel} tiene {lineas} lineas (<= {MAX_LINEAS_MODULO}): ya no "
            f"necesita allowlist — sacar la entrada"
        )


def test_allowlist_de_tamano_no_crece():
    """Ratchet solo-a-la-baja (Fase 3.5): cada modulo en ALLOWLIST_TAMANO
    tiene su techo exacto en ALLOWLIST_TAMANO_TECHO y no puede superarlo."""
    assert set(ALLOWLIST_TAMANO_TECHO) == set(ALLOWLIST_TAMANO), (
        "ALLOWLIST_TAMANO_TECHO debe tener exactamente las mismas claves que ALLOWLIST_TAMANO"
    )
    excedidos = {}
    for rel, techo in ALLOWLIST_TAMANO_TECHO.items():
        lineas = len((RAIZ / rel).read_text(encoding="utf-8").splitlines())
        if lineas > techo:
            excedidos[rel] = (lineas, techo)
    assert not excedidos, (
        f"modulos allowlisted crecieron sobre su techo del ratchet (actual, techo): {excedidos}"
    )


# ORBIT 04 decision 26 (sellada): la escritura de goals tiene UN SOLO dueno —
# app/goals_write.edita_goal. El CLI y el router de escritura DESPACHAN a esa
# funcion (regla 1, una decision un camino); una segunda copia del SQL de
# ads_optimizer_goal en cualquier superficie seria una segunda fuente de
# verdad sobre como se edita un goal. Patrones SQL (no menciones de
# docstring): lo que se prohibe es CONSULTAR/MUTAR la tabla desde otro lado.
# COMPILADOS con re.IGNORECASE y \s+ entre palabras (hallazgo #5 review 3.2):
# "uPdAtE\n\tads_optimizer_goal" (case/whitespace evadido) tambien detecta;
# una frase benigna sin verbo SQL delante ("...escritura de
# ads_optimizer_goal") no dispara. Ronda PR #258 (hallazgo CodeRabbit): el
# identificador acepta esquema opcional (`public.ads_optimizer_goal`) y
# comillas dobles (`"ads_optimizer_goal"`, `"public"."ads_optimizer_goal"`):
# sin eso, calificar o entrecomillar evadia el candado en silencio.
_IDENT_GOAL = r'(?:"?\w+"?\.)?"?ads_optimizer_goal"?'
_SQL_UPDATE_GOAL = rf"UPDATE\s+{_IDENT_GOAL}"
_SQL_INSERT_GOAL = rf"INSERT\s+INTO\s+{_IDENT_GOAL}"
_SQL_FROM_GOAL = rf"FROM\s+{_IDENT_GOAL}"
_SQL_DELETE_GOAL = rf"DELETE\s+FROM\s+{_IDENT_GOAL}"
_PATRONES_SQL_GOALS = tuple(
    re.compile(patron, re.IGNORECASE)
    for patron in (
        _SQL_FROM_GOAL,
        _SQL_UPDATE_GOAL,
        _SQL_INSERT_GOAL,
        _SQL_DELETE_GOAL,
    )
)
# El candado del escritor unico usa SOLO el UPDATE (SELECT si puede leer):
# mismo patron compilado, no una segunda copia del texto.
_PATRON_UPDATE_GOAL = re.compile(_SQL_UPDATE_GOAL, re.IGNORECASE)
_PATRON_INSERT_GOAL = re.compile(_SQL_INSERT_GOAL, re.IGNORECASE)
MODULOS_DESPACHAN_GOALS = ("app/cli.py", "app/api_write.py")


def _escritores_crudos_goals(raiz: Path) -> list[str]:
    """FABRICA 02 (A.5, DoD de la fila): escritores crudos de
    `ads_optimizer_goal` bajo `<raiz>/tools/` (UPDATE o INSERT del
    patron compilado): el escaneo que
    `test_escritura_de_goals_vive_solo_en_goals_write` usa sobre el repo
    real, extraido para poder probarlo con fuga sembrada
    (`test_candado_tools_caza_update_crudo_de_goals`)."""
    return sorted(
        p.relative_to(raiz).as_posix()
        for p in (raiz / "tools").rglob("*.py")
        if _PATRON_UPDATE_GOAL.search(p.read_text(encoding="utf-8"))
        or _PATRON_INSERT_GOAL.search(p.read_text(encoding="utf-8"))
    )


def test_escritura_de_goals_vive_solo_en_goals_write():
    """Candado de camino unico de goals (3.2): cli.py y api_write.py (a) NO
    contienen SQL contra ads_optimizer_goal y (b) importan app.goals_write en
    runtime; y NINGUN modulo de app/ fuera de goals_write.py escribe
    `UPDATE` o `INSERT` de ads_optimizer_goal (las lecturas de
    cycle/api_dashboard/apply si pueden: SELECT no es escritura). FABRICA 02
    (A.1): el candado cubre tambien tools/ (la herramienta de A.5 despacha a
    goals_write, jamas escribe crudo)."""
    for rel in MODULOS_DESPACHAN_GOALS:
        fuente = (RAIZ / rel).read_text(encoding="utf-8")
        sql_encontrado = [p.pattern for p in _PATRONES_SQL_GOALS if p.search(fuente)]
        assert not sql_encontrado, (
            f"{rel} contiene SQL contra ads_optimizer_goal ({sql_encontrado}): "
            "la escritura vive SOLO en app/goals_write.py (decision 26; "
            "despachar, no duplicar)"
        )
        assert "app.goals_write" in _imports_runtime(RAIZ / rel), (
            f"{rel} debe importar app.goals_write en runtime (camino unico de la edicion de goals)"
        )

    escritores = [
        p.relative_to(RAIZ).as_posix()
        for p in APP.rglob("*.py")
        if _PATRON_UPDATE_GOAL.search(p.read_text(encoding="utf-8"))
    ]
    assert escritores == ["app/goals_write.py"], (
        f"UPDATE de ads_optimizer_goal fuera de app/goals_write.py (decision "
        f"26, un solo dueno): {escritores}"
    )

    escritores_insert = [
        p.relative_to(RAIZ).as_posix()
        for p in APP.rglob("*.py")
        if _PATRON_INSERT_GOAL.search(p.read_text(encoding="utf-8"))
    ]
    assert escritores_insert == ["app/goals_write.py"], (
        f"INSERT de ads_optimizer_goal fuera de app/goals_write.py (crea_goal, "
        f"FABRICA 01): {escritores_insert}"
    )

    escritores_tools = _escritores_crudos_goals(RAIZ)
    assert escritores_tools == [], (
        f"escritura cruda de ads_optimizer_goal en tools/ (FABRICA 02 A.1: "
        f"los tools despachan a app.goals_write): {escritores_tools}"
    )


def test_candado_tools_caza_update_crudo_de_goals(tmp_path):
    """Regla 9 (FABRICA 02, A.5): el candado de escritor unico en `tools/`
    DETECTA: la copia del tool con un `UPDATE ads_optimizer_goal` crudo
    sembrado aparece listada por el helper (el detector muerde). La fuga
    se siembra en los dos tools que despachan goals."""
    tools = tmp_path / "tools"
    tools.mkdir()
    fuga = '\n# fuga sembrada (regla 9):\n_FUGA = "UPDATE ads_optimizer_goal SET x = 1"\n'
    for nombre in ("harvest_excepcion.py", "goals_modo_grupo.py"):
        (tools / nombre).write_text(
            (RAIZ / "tools" / nombre).read_text(encoding="utf-8") + fuga,
            encoding="utf-8",
        )
    assert _escritores_crudos_goals(tmp_path) == [
        "tools/goals_modo_grupo.py",
        "tools/harvest_excepcion.py",
    ]


def test_patrones_sql_goals_resisten_case_y_whitespace():
    """#5 (hallazgo review 3.2): el candado escaneaba cadenas LITERALES —
    "uPdAtE\\n\\tads_optimizer_goal" lo evadia con case/whitespace. Los
    patrones van compilados (IGNORECASE, \\s+): la evasion DETECTA y una frase
    benigna sin verbo SQL delante no dispara falso positivo. FABRICA 02
    (A.1): el alcance cubre tools/ (ver el test de escritor unico). Ronda
    PR #258 (hallazgo CodeRabbit): el identificador con esquema
    (`public.ads_optimizer_goal`) o entre comillas (`"ads_optimizer_goal"`)
    tambien DETECTA; las menciones benignas con esquema o comillas pero SIN
    verbo SQL no disparan."""
    assert _PATRON_UPDATE_GOAL.search("uPdAtE\n\tads_optimizer_goal")
    assert any(p.search("fRoM   ads_optimizer_goal") for p in _PATRONES_SQL_GOALS)
    assert _PATRON_UPDATE_GOAL.search("UPDATE public.ads_optimizer_goal SET x = 1")
    assert _PATRON_INSERT_GOAL.search('INSERT INTO "ads_optimizer_goal" (a)')
    assert _PATRON_UPDATE_GOAL.search('UPDATE "public"."ads_optimizer_goal" SET x = 1')
    assert any(p.search("DELETE FROM public.ads_optimizer_goal") for p in _PATRONES_SQL_GOALS)
    benigno = "el UNICO camino de escritura de ads_optimizer_goal (decision 26)"
    assert not any(p.search(benigno) for p in _PATRONES_SQL_GOALS)
    for variante in (
        "el UNICO camino de escritura de public.ads_optimizer_goal (decision 26)",
        'el UNICO camino de escritura de "ads_optimizer_goal" (decision 26)',
    ):
        assert not any(p.search(variante) for p in _PATRONES_SQL_GOALS), variante
    assert TOOLS.is_dir(), "el candado de escritor unico escanea tools/"


# ---------------------------------------------------------------------------
# ORBIT 05 preflight 1.3 (decision sellada 3): el snapshot de listas del
# backup pre-cutover es un TOOL del repo con test, no codigo inline. Allowlist
# POSITIVA de los imports de runtime de tools/snapshot_listas.py: stdlib + el
# cliente de LECTURA (app.ads.client), credenciales, estructura y redaccion.
# Ampliarla exige editar este archivo a proposito (mismo trato que
# ALLOWLIST_TAMANO: decision visible en diff y review, jamas deriva
# silenciosa). El tool JAMAS entra a PERMITIDOS_IMPORTAR_ADS_WRITE: no tiene
# porque importar write y el candado
# test_imports_del_cliente_de_escritura_acotados ya escanea tools/ entero.
# Sincronizada con los imports del tool (incluye los "modulo.alias" que
# _imports_runtime registra para cada from-import).
# ---------------------------------------------------------------------------
ALLOWLIST_IMPORTS_SNAPSHOT_LISTAS = frozenset(
    {
        "__future__",
        "__future__.annotations",
        "argparse",
        # contextlib / stat / tempfile: endurecimiento de la escritura
        # (hallazgos Greptile + CodeRabbit PR #48) — temporal EXCLUSIVO con
        # mkstemp (nada de nombre predecible), modo 700 impuesto al out_dir
        # preexistente y limpieza del temporal si algo revienta.
        "contextlib",
        "datetime",
        "json",
        "os",
        "stat",
        "sys",
        "tempfile",
        "pathlib",
        "pathlib.Path",
        "typing",
        "typing.TYPE_CHECKING",
        "app.ads.client",
        "app.ads.client.AdsClient",
        "app.ads.config",
        "app.ads.config.AdsCredentials",
        "app.ads.structure",
        "app.ads.structure.PATH_KEYWORDS",
        "app.ads.structure.PATH_NEGATIVE_KEYWORDS",
        "app.ads.structure.PATH_TARGETS",
        "app.ads.structure.listar_todo",
        "app.ads.structure.perfiles_aceptados",
        "app.redaction",
        "app.redaction.scrub",
    }
)


def test_snapshot_listas_solo_importa_lectura():
    """El snapshot de listas es SOLO lectura: sus imports de runtime deben ser
    subconjunto de la allowlist positiva. Un import de mas es una decision de
    arquitectura: se suma EDITANDO este archivo (visible en diff y review).

    Residual DECLARADO (hallazgo reviewer 1.3): la allowlist nombra
    app.ads.structure ENTERO, asi que un caller hipotetico podria llegar a
    sync_structure por atributo sin disparar — granularidad aceptada: el
    modelo de amenaza es deriva accidental, no malicia, y reusar structure es
    el diseno (reusar, no reescribir)."""
    extras = (
        _imports_runtime(RAIZ / "tools" / "snapshot_listas.py") - ALLOWLIST_IMPORTS_SNAPSHOT_LISTAS
    )
    assert not extras, (
        f"tools/snapshot_listas.py importa por fuera de la allowlist de "
        f"lectura: {sorted(extras)} — ampliar ALLOWLIST_IMPORTS_SNAPSHOT_LISTAS "
        "exige editar tests/test_architecture.py a proposito"
    )
    assert "tools/snapshot_listas.py" not in PERMITIDOS_IMPORTAR_ADS_WRITE, (
        "el snapshot jamas debe habilitarse para importar app.ads.write"
    )
    # Cierre barato del hueco AST (hallazgo reviewer 1.3): __import__("...")
    # y importlib.import_module no producen nodos de import y la allowlist no
    # los ve. Un tool read-only no tiene razon legitima de import dinamico:
    # escaneo de texto; ampliarlo exige editar este archivo a proposito.
    fuente = (RAIZ / "tools" / "snapshot_listas.py").read_text(encoding="utf-8")
    for patron in ("__import__(", "import_module("):
        assert patron not in fuente, (
            f"tools/snapshot_listas.py usa import dinamico ({patron!r}): el "
            "candado de allowlist no lo ve — justificarlo y editar "
            "tests/test_architecture.py a proposito"
        )


def test_allowlist_snapshot_caza_import_de_escritura(tmp_path):
    """Regla 9: si manana el tool importara app.ads.write, la allowlist
    (subconjunto) lo detecta: la copia del tool con la linea agregada REBENTA
    con el import de mas identificado (el detector muerde)."""
    fuente = (RAIZ / "tools" / "snapshot_listas.py").read_text(encoding="utf-8")
    fuga = tmp_path / "snapshot_listas_fuga.py"
    fuga.write_text(fuente + "from app.ads.write import AdsWriteClient\n", encoding="utf-8")
    imp = _imports_runtime(fuga)
    assert "app.ads.write" in _violaciones(imp, ("app.ads.write",))
    extras = imp - ALLOWLIST_IMPORTS_SNAPSHOT_LISTAS
    assert "app.ads.write" in extras and "app.ads.write.AdsWriteClient" in extras


# FABRICA 01 (plans/fabrica-01.md tarea 10): allowlist POSITIVA de los imports
# de runtime de tools/fabrica_campanas.py (mismo trato que snapshot_listas).
# El tool MUTA Amazon con HTTP propio: jamas app.ads.write (candado
# test_imports_del_cliente_de_escritura_acotados) y sus escrituras internas
# van SOLO por los caminos unicos: app.goals_write (goals) y
# app.ads.structure.sync_structure (ad_entity). Ampliarla = editar este
# archivo a proposito. D-GLM-7-10-7: lista = imports REALES post 7-9.
ALLOWLIST_IMPORTS_FABRICA_CAMPANAS = frozenset(
    {
        "__future__",
        "__future__.annotations",
        "argparse",
        "logging",
        "sys",
        "app",
        "app.ads.campana_config",
        "app.ads.campana_config.presupuesto_p90",
        "app.db",
        "app.db.connect",
        "app.fabrica_datos",
        "app.fabrica_datos.Abortar",
        "app.fabrica_lotes",
        "app.fabrica_motor",
        "app.fabrica_plan",
        "app.fabrica_registro",
        "app.fabrica_registro._dsn_read",
        "app.fabrica_registro._log",
        "app.redaction",
        "app.redaction.install_scrub_filter",
    }
)


def test_app_nunca_importa_tools():
    """Fase 3.2 (C3): ningun modulo de produccion en `app/` puede importar
    de `tools` en runtime. Los scripts de `tools/` envuelven a `app/`,
    nunca al reves."""
    infracciones: dict[str, list[str]] = {}
    for p in sorted(APP.rglob("*.py")):
        imps = _imports_runtime(p)
        malos = sorted(i for i in imps if i == "tools" or i.startswith("tools."))
        if malos:
            infracciones[p.relative_to(RAIZ).as_posix()] = malos
    assert not infracciones, (
        f"modulos en app/ importan desde tools/ (inversion de dependencias): {infracciones}"
    )


def test_fabrica_campanas_solo_importa_lo_declarado():
    extras = (
        _imports_runtime(RAIZ / "tools" / "fabrica_campanas.py")
        - ALLOWLIST_IMPORTS_FABRICA_CAMPANAS
    )
    assert not extras, (
        f"tools/fabrica_campanas.py importa por fuera de su allowlist: {sorted(extras)} — "
        "ampliar ALLOWLIST_IMPORTS_FABRICA_CAMPANAS exige editar tests/test_architecture.py"
    )
    assert "tools/fabrica_campanas.py" not in PERMITIDOS_IMPORTAR_ADS_WRITE
    fuente = (RAIZ / "tools" / "fabrica_campanas.py").read_text(encoding="utf-8")
    for patron in ("__import__(", "import_module(", "app.apply"):
        assert patron not in fuente, f"tools/fabrica_campanas.py usa {patron!r}"


def test_fabrica_guard_main_es_lo_ultimo_del_archivo():
    """FABRICA 01: el tool entra por stdin (`python - < file`) y main()
    despacha funciones definidas mas abajo; el guard __main__ es LO ULTIMO."""
    lineas = [
        linea
        for linea in (RAIZ / "tools" / "fabrica_campanas.py")
        .read_text(encoding="utf-8")
        .splitlines()
        if linea.strip() and not linea.strip().startswith("#")
    ]
    idx = next(
        i for i, linea in enumerate(lineas) if linea.startswith('if __name__ == "__main__":')
    )
    resto = lineas[idx + 1 :]
    assert all(linea.startswith((" ", "\t")) for linea in resto), (
        f"codigo top-level despues del guard __main__ (linea {idx}): {resto}"
    )


def test_allowlist_fabrica_caza_import_de_escritura(tmp_path):
    """Regla 9: la copia del tool con `from app.ads.write import AdsWriteClient`
    queda fuera de la allowlist Y dispara el candado general."""
    fuente = (RAIZ / "tools" / "fabrica_campanas.py").read_text(encoding="utf-8")
    fuga = tmp_path / "fabrica_fuga.py"
    fuga.write_text(fuente + "from app.ads.write import AdsWriteClient\n", encoding="utf-8")
    imp = _imports_runtime(fuga)
    assert "app.ads.write" in _violaciones(imp, ("app.ads.write",))
    assert "app.ads.write" in imp - ALLOWLIST_IMPORTS_FABRICA_CAMPANAS


# FABRICA 02 (A.5): allowlist POSITIVA de los imports de runtime de
# tools/harvest_excepcion.py (mismo trato que fabrica_campanas): el tool es
# solo Postgres + app_admin, cero Amazon, cero apply. Solo stdlib de CLI
# (argparse, datetime, hashlib, os, sys), app.db (connect), app.goals_write
# (el UNICO camino de escritura de goals, que el tool despacha) y
# app.optimizer.harvest_destino (lectura + simulacion del destino).
# Sincronizada con los imports reales (incluye los "modulo.alias" que
# _imports_runtime registra por cada from-import). Ampliarla = editar este
# archivo a proposito.
ALLOWLIST_IMPORTS_HARVEST_EXCEPCION = frozenset(
    {
        "__future__",
        "__future__.annotations",
        "argparse",
        "datetime",
        "hashlib",
        "os",
        "sys",
        "app.db",
        "app.db.OrbitDbError",
        "app.db.connect",
        "app.ceremonia",
        "app.ceremonia.ErrorCeremonia",
        "app.ceremonia.agrega_flags_ceremonia",
        "app.ceremonia.valida_ceremonia",
        "app.goals_write",
        "app.goals_write.GoalInexistente",
        "app.goals_write.GoalInvalido",
        "app.goals_write.edita_goal",
        "app.optimizer.harvest_destino",
        "app.optimizer.harvest_destino.DestinoHarvest",
        "app.optimizer.harvest_destino.RESUELTO_EXCEPCION",
        "app.optimizer.harvest_destino.RESUELTO_GRUPO",
        "app.optimizer.harvest_destino.SaltoHarvest",
        "app.optimizer.harvest_destino.resolver_destino",
        "app.optimizer.harvest_destino.simula_excepcion",
    }
)


def test_harvest_excepcion_solo_importa_lo_declarado():
    """A.5: el tool solo importa lo declarado (stdlib CLI + app.db +
    app.goals_write + harvest_destino). Un import de mas (Amazon, apply,
    red) es una decision de arquitectura: se suma EDITANDO este archivo.
    """
    extras = (
        _imports_runtime(RAIZ / "tools" / "harvest_excepcion.py")
        - ALLOWLIST_IMPORTS_HARVEST_EXCEPCION
    )
    assert not extras, (
        f"tools/harvest_excepcion.py importa por fuera de su allowlist: {sorted(extras)} — "
        "ampliar ALLOWLIST_IMPORTS_HARVEST_EXCEPCION exige editar "
        "tests/test_architecture.py"
    )
    assert "tools/harvest_excepcion.py" not in PERMITIDOS_IMPORTAR_ADS_WRITE, (
        "el tool jamas debe habilitarse para importar app.ads.write"
    )
    fuente = (RAIZ / "tools" / "harvest_excepcion.py").read_text(encoding="utf-8")
    for patron in ("__import__(", "import_module(", "app.apply", "httpx"):
        assert patron not in fuente, f"tools/harvest_excepcion.py usa {patron!r}"


def test_allowlist_harvest_excepcion_caza_import_de_escritura(tmp_path):
    """Regla 9: la copia del tool con `from app.ads.write import AdsWriteClient`
    queda fuera de la allowlist Y dispara el candado general."""
    fuente = (RAIZ / "tools" / "harvest_excepcion.py").read_text(encoding="utf-8")
    fuga = tmp_path / "excepcion_fuga.py"
    fuga.write_text(fuente + "from app.ads.write import AdsWriteClient\n", encoding="utf-8")
    imp = _imports_runtime(fuga)
    assert "app.ads.write" in _violaciones(imp, ("app.ads.write",))
    assert "app.ads.write" in imp - ALLOWLIST_IMPORTS_HARVEST_EXCEPCION


# Modo de goals con ceremonia (precondicion de D.3): allowlist POSITIVA de
# los imports de runtime de tools/goals_modo_grupo.py (mismo trato que
# harvest_excepcion). El tool MUTA goals SOLO por app.goals_write.edita_goal
# y lee el meet de app.optimizer.goals (reusar, no reescribir); jamas Amazon,
# apply ni red. Ampliarla = editar este archivo a proposito.
ALLOWLIST_IMPORTS_GOALS_MODO_GRUPO = frozenset(
    {
        "__future__",
        "__future__.annotations",
        "argparse",
        "datetime",
        "hashlib",
        "os",
        "sys",
        "app.db",
        "app.db.OrbitDbError",
        "app.db.connect",
        "app.ceremonia",
        "app.ceremonia.ErrorCeremonia",
        "app.ceremonia.valida_ceremonia",
        "app.goals_write",
        "app.goals_write.GoalInexistente",
        "app.goals_write.GoalInvalido",
        "app.goals_write.edita_goal",
        "app.optimizer.goals",
        "app.optimizer.goals.CLAVE_SETTING_MODO",
        "app.optimizer.goals.modo_desde_settings",
        "app.optimizer.goals.modo_efectivo",
    }
)


def test_goals_modo_grupo_solo_importa_lo_declarado():
    """El tool de modo de grupo solo importa lo declarado (stdlib CLI +
    app.db + app.goals_write + app.optimizer.goals). Un import de mas
    (Amazon, apply, red) es una decision de arquitectura: se suma
    EDITANDO este archivo."""
    extras = (
        _imports_runtime(RAIZ / "tools" / "goals_modo_grupo.py")
        - ALLOWLIST_IMPORTS_GOALS_MODO_GRUPO
    )
    assert not extras, (
        f"tools/goals_modo_grupo.py importa por fuera de su allowlist: {sorted(extras)} — "
        "ampliar ALLOWLIST_IMPORTS_GOALS_MODO_GRUPO exige editar "
        "tests/test_architecture.py"
    )
    assert "tools/goals_modo_grupo.py" not in PERMITIDOS_IMPORTAR_ADS_WRITE, (
        "el tool jamas debe habilitarse para importar app.ads.write"
    )
    fuente = (RAIZ / "tools" / "goals_modo_grupo.py").read_text(encoding="utf-8")
    for patron in ("__import__(", "import_module(", "app.apply", "httpx"):
        assert patron not in fuente, f"tools/goals_modo_grupo.py usa {patron!r}"


def test_allowlist_goals_modo_grupo_caza_import_de_escritura(tmp_path):
    """Regla 9: la copia del tool con `from app.ads.write import AdsWriteClient`
    queda fuera de la allowlist Y dispara el candado general."""
    fuente = (RAIZ / "tools" / "goals_modo_grupo.py").read_text(encoding="utf-8")
    fuga = tmp_path / "modo_grupo_fuga.py"
    fuga.write_text(fuente + "from app.ads.write import AdsWriteClient\n", encoding="utf-8")
    imp = _imports_runtime(fuga)
    assert "app.ads.write" in _violaciones(imp, ("app.ads.write",))
    assert "app.ads.write" in imp - ALLOWLIST_IMPORTS_GOALS_MODO_GRUPO


def test_fabrica_plan_es_puro():
    """app/fabrica_plan.py no importa IO (misma frontera que el motor)."""
    fugas = _violaciones(_imports_runtime(RAIZ / "app" / "fabrica_plan.py"), PROHIBIDOS_MOTOR)
    assert not fugas, f"app/fabrica_plan.py debe ser puro: {fugas}"


# MELI ADS 01 (M3): la politica de propuestas es un motor PURO — sin red, sin
# base, sin cliente MeLi y sin reloj. La lectura vive en ciclo.py; si la
# politica importara IO, el replay de una evaluacion dejaria de ser
# determinista y la base podria cambiar entre la lectura y la decision.
PROHIBIDOS_MELI_ADS_POLITICA = (
    "httpx",
    "psycopg",
    "app.db",
    "app.ads",
    "app.meli",
    "<import-relativo-nivel-2>",
)


def test_meli_ads_politica_es_pura():
    """`app/meli_ads/politica.py` no hace IO ni habla con MeLi ni con Postgres."""
    ruta = APP / "meli_ads" / "politica.py"
    assert ruta.is_file(), "falta app/meli_ads/politica.py"
    fugas = _violaciones(_imports_runtime(ruta), PROHIBIDOS_MELI_ADS_POLITICA)
    assert not fugas, f"app/meli_ads/politica.py debe ser puro: {fugas}"


def test_candado_meli_ads_politica_caza_fuga_sembrada(tmp_path):
    """Regla 9: cada fuga sembrada dispara el candado de la politica."""
    fuga = tmp_path / "politica_fuga.py"
    fuga.write_text(
        "import httpx\n"
        "import psycopg\n"
        "from app.db import connect\n"
        "from app.meli import client\n"
        "from .. import db\n",
        encoding="utf-8",
    )
    violaciones = set(_violaciones(_imports_runtime(fuga), PROHIBIDOS_MELI_ADS_POLITICA))
    assert {
        "httpx",
        "psycopg",
        "app.db",
        "app.meli",
        "<import-relativo-nivel-2>",
    } <= violaciones


# Modulos de MeLi Ads que SI hacen IO (base o HTTP). Todo lo demas del paquete,
# incluido `reglas/`, decide sin IO para que el replay de un ciclo sea
# determinista.
MELI_ADS_CON_IO = ("ciclo", "ingesta", "fuente", "lectura", "modo", "descarte")


def _modulos_puros_de_meli_ads() -> list[Path]:
    paquete = APP / "meli_ads"
    return [
        ruta
        for ruta in sorted(paquete.rglob("*.py"))
        if ruta.relative_to(paquete).with_suffix("").as_posix() not in MELI_ADS_CON_IO
    ]


def test_meli_ads_motor_es_puro():
    """Tipos, metricas, campanas, pruebas, reglas, aperturas y politica sin IO."""
    fugas = {
        ruta.relative_to(RAIZ).as_posix(): encontradas
        for ruta in _modulos_puros_de_meli_ads()
        if (encontradas := _violaciones(_imports_runtime(ruta), PROHIBIDOS_MELI_ADS_POLITICA))
    }
    assert not fugas, f"modulos de MeLi Ads que deben ser puros: {fugas}"


def _imports_diferidos_de_meli_ads(ruta: Path) -> list[str]:
    """Imports de `app.meli_ads` dentro de una funcion y bloques `TYPE_CHECKING`:
    las dos formas de esconder un ciclo entre modulos del paquete."""
    hallazgos = []
    for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
        if _es_bloque_type_checking(nodo):
            hallazgos.append(f"linea {nodo.lineno}: bloque TYPE_CHECKING")
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for interno in ast.walk(nodo):
            if isinstance(interno, ast.ImportFrom):
                modulos = [f"{interno.module}.{alias.name}" for alias in interno.names]
            elif isinstance(interno, ast.Import):
                modulos = [alias.name for alias in interno.names]
            else:
                continue
            hallazgos += [
                f"linea {interno.lineno}: {m}" for m in modulos if m.startswith("app.meli_ads")
            ]
    return hallazgos


def test_meli_ads_sin_imports_diferidos():
    """Las dependencias del motor van en un solo sentido, sin atajos."""
    fugas = {
        ruta.relative_to(RAIZ).as_posix(): hallazgos
        for ruta in _modulos_puros_de_meli_ads()
        if (hallazgos := _imports_diferidos_de_meli_ads(ruta))
    }
    assert not fugas, f"MeLi Ads con imports diferidos o TYPE_CHECKING: {fugas}"


PROHIBIDOS_MODO_CONFIG = ("httpx", "psycopg", "app.db", "app.config_write")


def test_modo_config_de_promos_y_meli_ads_son_puros():
    """MELI FIXES 02 2.2: los `modo_config.py` son reglas sin base y no
    importan `config_write`, que los compone (un import inverso es un ciclo)."""
    for rel in ("meli_ads/modo_config.py", "promos/modo_config.py"):
        ruta = APP / rel
        assert ruta.is_file(), f"falta app/{rel}"
        fugas = _violaciones(_imports_runtime(ruta), PROHIBIDOS_MODO_CONFIG)
        assert not fugas, f"app/{rel} debe ser puro: {fugas}"


def test_config_version_tiene_un_solo_escritor():
    """Regla 1: el unico `INSERT INTO config_version` de app/ y tools/ es el
    de `config_write`."""
    patron = re.compile(r'INSERT\s+INTO\s+(?:"?\w+"?\.)?"?config_version\b', re.IGNORECASE)
    escritores = sorted(
        p.relative_to(RAIZ).as_posix()
        for raiz in (APP, TOOLS)
        for p in raiz.rglob("*.py")
        if patron.search(p.read_text(encoding="utf-8"))
    )
    assert escritores == ["app/config_write.py"], (
        f"INSERT de config_version fuera de app/config_write.py: {escritores}"
    )


def test_motivos_indeterminados_viven_en_un_solo_modulo():
    """MELI CAMPANAS 02 (detalle 9): una sola fuente para los motivos.

    `MOTIVOS_INDETERMINADOS` se define SOLO en `campanas.py`; las reglas lo
    importan. Dos copias divergen y una propuesta que
    deberia esperar quedaria cerrada por dato faltante.
    """
    apariciones = [
        p.relative_to(RAIZ).as_posix()
        for p in (APP / "meli_ads").rglob("*.py")
        if "MOTIVOS_INDETERMINADOS = " in p.read_text(encoding="utf-8")
    ]
    assert apariciones == ["app/meli_ads/campanas.py"], (
        f"MOTIVOS_INDETERMINADOS debe definirse una sola vez: {apariciones}"
    )


def _llamadas_en_meli_ads(nombre: str) -> list[str]:
    """`modulo:linea` de cada llamada a `nombre(...)` o `x.nombre(...)`."""
    sitios = []
    for ruta in sorted((APP / "meli_ads").rglob("*.py")):
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if not isinstance(nodo, ast.Call):
                continue
            funcion = nodo.func
            llamado = funcion.attr if isinstance(funcion, ast.Attribute) else None
            if isinstance(funcion, ast.Name):
                llamado = funcion.id
            if llamado == nombre:
                sitios.append(f"{ruta.relative_to(RAIZ).as_posix()}:{nodo.lineno}")
    return sitios


def test_meli_ads_tiene_una_sola_guarda_de_apertura():
    """MELI FIXES 03 2.1: el cooldown se consulta en un solo sitio."""
    sitios = _llamadas_en_meli_ads("en_cooldown")
    assert len(sitios) == 1, f"la guarda de apertura debe vivir en un solo sitio: {sitios}"


def test_meli_ads_solo_reglas_base_construye_propuestas():
    """MELI FIXES 03 2.1: abrir y refrescar salen de la misma tarjeta."""
    sitios = _llamadas_en_meli_ads("PropuestaNueva")
    modulos = sorted({sitio.split(":")[0] for sitio in sitios})
    assert modulos == ["app/meli_ads/reglas/base.py"], f"PropuestaNueva fuera de base: {sitios}"


# ---------------------------------------------------------------------------
# UNA SOLA FUENTE DE MONEDA POR PLATAFORMA (correccion del lead, ORBIT 06 0.2)
# ---------------------------------------------------------------------------


# Las UNICAS definiciones permitidas del mapa plataforma -> moneda, cada una
# con su razon declarada EN EL CODIGO:
#   - app/optimizer/bid.py : PLATAFORMAS_MONEDA, la fuente de la capa de
#     DECISIONES; la importan app/api.py, app/api_dashboard.py y app/listings.py.
#   - app/ads/write.py     : PLATAFORMA_MONEDA, congelada (MappingProxyType) y
#     declarada a proposito como el mapa de la capa HTTP ("capa distinta, misma
#     ley"). DEUDA CONOCIDA: consolidarla con la del motor es candidato de
#     revision, pero NO se toca el cliente de escritura sellado por una
#     constante — se declara y se revisa en su fase.
#   - app/ads/structure_api.py : _PAIS_PLATAFORMA_MONEDA, forma DISTINTA
#     (codigo de pais -> (plataforma, moneda)) y proposito distinto: resolver
#     el perfil de Amazon durante el discovery, no decidir dinero. Se declara
#     porque codifica la misma ley en otra forma. (Hallazgo de la cross-review
#     kimi 2026-08-30: la version anterior de este candado NO la veia —solo
#     miraba claves `amazon_*` con valores string— y el commit afirmaba que
#     solo habia tres definiciones. Eran CUATRO, y el comentario original de
#     app/listings.py que la citaba tenia razon.)
DEFINICIONES_MONEDA_DECLARADAS = frozenset(
    {"app/optimizer/bid.py", "app/ads/write.py", "app/ads/structure_api.py"}
)

_MONEDAS_CONOCIDAS = ("MXN", "USD")


def _es_moneda(nodo: ast.expr) -> bool:
    """El valor codifica una moneda: 'MXN'/'USD' suelto o dentro de una tupla."""
    if isinstance(nodo, ast.Constant):
        return nodo.value in _MONEDAS_CONOCIDAS
    if isinstance(nodo, ast.Tuple):
        return any(isinstance(e, ast.Constant) and e.value in _MONEDAS_CONOCIDAS for e in nodo.elts)
    return False


def _mapas_de_moneda(raiz: Path = RAIZ) -> dict[str, list[int]]:
    """Modulos de app/ que definen un dict literal que ata algo a una moneda.

    Detecta las DOS formas vistas en el repo: `{"amazon_xx": "MXN"}` (mapa de
    la capa de decisiones / HTTP) y `{"MX": ("amazon_mx", "MXN")}` (el de
    discovery de perfiles). El criterio es el VALOR —que sea o contenga una
    moneda— y no la forma de la clave: mirar solo claves `amazon_*` dejaba
    pasar la segunda forma (hallazgo kimi 2026-08-30).

    `raiz` es parametro para que el test de poder discriminante trabaje sobre
    un arbol temporal y NO escriba dentro del repo (mismo hallazgo).
    """
    hallazgos: dict[str, list[int]] = {}
    for py in sorted((raiz / "app").rglob("*.py")):
        arbol = ast.parse(py.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Dict):
                continue
            # El criterio es el VALOR, y se evalua sobre los valores que se
            # pueden leer estaticamente. Las claves NO se filtran (hallazgo 1
            # de qwen, 2026-08-30): exigir que TODAS fueran constantes
            # ACHICABA la deteccion — un mapa con claves mixtas
            # (`{plataforma: "MXN", "amazon_mx": "MXN"}`) o con `**base` se
            # escapaba, que es el punto ciego inverso al que se corrigio.
            # Con `**`, ast pone key=None: esa entrada NO es evidencia y se
            # ignora, pero el resto del dict si se evalua.
            #
            # Lo que NO se ignora es un valor calculado en una entrada normal
            # (hallazgo MEDIA de glm-5.3, 2026-08-30): saltar todo lo no
            # literal hacia marcar `{"mx": "MXN", "tasa": get_tasa()}` como
            # mapa de moneda, un ensanchamiento mas alla del `**` que el
            # commit anterior documentaba, y sin fixture que lo sellara. Por
            # eso el criterio se aplica a TODAS las entradas con clave real:
            # si alguna trae un valor que no se puede leer estaticamente, el
            # dict no califica.
            entradas = [v for k, v in zip(nodo.keys, nodo.values, strict=True) if k is not None]
            if entradas and all(_es_moneda(v) for v in entradas):
                rel = py.relative_to(raiz).as_posix()
                hallazgos.setdefault(rel, []).append(nodo.lineno)
    return hallazgos


def test_una_sola_fuente_de_moneda_por_plataforma():
    """Regla 2 (una sola fuente por numero) aplicada a la moneda.

    La fuente es `PLATAFORMAS_MONEDA` de app/optimizer/bid.py y NADIE mas
    define su propio mapa: se importa. Hoy dos mapas coincidirian, pero un
    tercer marketplace actualizaria uno y no el otro, y en este proyecto ese
    error ya se pago caro (sales_history reportando MXN para amazon_us: 18.66x
    SIEMPRE a favor de "todo es rentabilisimo").

    Historia: la entrega de la 0.2 definia `MONEDA_POR_PLATAFORMA` en
    app/listings.py, identico al del motor. El lead lo unifico al importarlo.
    """
    hallazgos = _mapas_de_moneda()
    extras = set(hallazgos) - DEFINICIONES_MONEDA_DECLARADAS
    assert not extras, (
        f"mapa de moneda por plataforma NO declarado en: {sorted(extras)}. "
        "Importa PLATAFORMAS_MONEDA de app/optimizer/bid.py en vez de escribir "
        "uno propio (el motor es puro y no importa de afuera, pero importar DEL "
        "motor si esta permitido, y es lo que ya hacen api.py y api_dashboard.py). "
        "Si de verdad hace falta otra definicion, se agrega a "
        "DEFINICIONES_MONEDA_DECLARADAS con su razon escrita, como las dos que hay."
    )
    assert hallazgos, "no se encontro NINGUN mapa de moneda: el detector dejo de morder"
    # La allowlist se limpia sola: una entrada que ya no define un mapa es
    # permiso muerto que deja pasar una duplicacion futura sin avisar (mismo
    # criterio que ALLOWLIST_TAMANO).
    obsoletas = DEFINICIONES_MONEDA_DECLARADAS - set(hallazgos)
    assert not obsoletas, (
        f"DEFINICIONES_MONEDA_DECLARADAS tiene entradas que ya no definen un "
        f"mapa de moneda: {sorted(obsoletas)}. Quitalas: un permiso muerto "
        "deja pasar la proxima duplicacion en silencio."
    )


def test_detector_de_moneda_caza_las_dos_formas(tmp_path):
    """Regla 9: el candado MUERDE, y muerde las DOS formas que existen.

    Trabaja sobre un arbol TEMPORAL, jamas sobre `app/` del repo: la version
    anterior escribia un modulo de prueba dentro del arbol fuente y lo borraba
    en un `finally` — si el proceso moria en medio quedaba basura en el repo, y
    con pytest-xdist otros tests que barren `app/` podian ver el fantasma
    (hallazgo kimi 2026-08-30).
    """
    app = tmp_path / "app"
    app.mkdir()
    (app / "plano.py").write_text(
        'MIO = {"amazon_mx": "MXN", "amazon_us": "USD"}\n', encoding="utf-8"
    )
    (app / "por_pais.py").write_text(
        'OTRO = {"MX": ("amazon_mx", "MXN"), "US": ("amazon_us", "USD")}\n', encoding="utf-8"
    )
    (app / "inocente.py").write_text('CAPS = {"bid": 10, "pause": 2}\n', encoding="utf-8")
    # Hallazgo 4 de qwen (2026-08-30): las reglas de descarte del detector no
    # estaban selladas por ningun fixture, y son justo el codigo del cuerpo.
    (app / "claves_mixtas.py").write_text(
        'P = "amazon_mx"\nMIXTO = {P: "MXN", "amazon_us": "USD"}\n', encoding="utf-8"
    )
    (app / "esparcido.py").write_text(
        'BASE = {}\nCON_SPREAD = {**BASE, "amazon_mx": "MXN"}\n', encoding="utf-8"
    )
    (app / "vacio.py").write_text("NADA = {}\n", encoding="utf-8")
    # Hallazgo MEDIA de glm-5.3 (2026-08-30): una moneda literal conviviendo
    # con un valor CALCULADO no es un mapa de moneda, y la version anterior
    # del detector la marcaba porque ignoraba todo lo no literal.
    (app / "con_calculo.py").write_text(
        'def t(): return 1\nMIXTO_VALOR = {"mx": "MXN", "tasa": t()}\n', encoding="utf-8"
    )

    hallazgos = _mapas_de_moneda(tmp_path)

    assert "app/plano.py" in hallazgos, "no caza la forma plataforma -> moneda"
    assert "app/por_pais.py" in hallazgos, (
        "no caza la forma pais -> (plataforma, moneda): es la que se le escapo "
        "a la primera version del candado"
    )
    assert "app/claves_mixtas.py" in hallazgos, (
        "no caza un mapa con claves mixtas: es el punto ciego que introdujo la "
        "correccion anterior al exigir que TODAS las claves fueran constantes"
    )
    assert "app/esparcido.py" in hallazgos, (
        "no caza un mapa con `**base`: el spread no es evidencia, pero el resto "
        "del dict si se evalua"
    )
    assert "app/inocente.py" not in hallazgos, "falso positivo: un dict sin monedas no cuenta"
    assert "app/vacio.py" not in hallazgos, "falso positivo: un dict vacio no es un mapa de moneda"
    assert "app/con_calculo.py" not in hallazgos, (
        "falso positivo: una moneda literal junto a un valor CALCULADO no es un "
        "mapa de moneda; ignorar lo no literal ensanchaba el candado de mas"
    )


def test_biblioteca_sin_apply_ni_escritura_ni_red():
    """FABRICA 02 (A.4): `app/biblioteca.py` es contabilidad derivada — no
    importa modulos de apply (ellos importan AQUI: un import inverso
    cerraria el ciclo y engordaria modulos ya en allowlist de tamano),
    ni `app.ads.write` (la biblioteca no habla con Amazon; el candado
    general ya lo cubre y aqui queda la razon junto a los apply), ni
    `httpx` (cero red). Solo `psycopg`, higiene (normalizacion) y
    notifica (alerta)."""
    prohibidos = (
        *(f"app.{p.stem}" for p in sorted(APP.glob("apply*.py"))),
        "app.ads.write",
        "httpx",
    )
    fugas = _violaciones(_imports_runtime(RAIZ / "app" / "biblioteca.py"), prohibidos)
    assert not fugas, f"app/biblioteca.py importa fuera de su frontera: {fugas}"


def test_spapi_vigilante_sin_ads_directo():
    """Vigilante SP-API: misma regla que salud.py — cero import DIRECTO
    de app.ads (AST, ni siquiera diferido en funciones). Solo stdlib CLI
    + app.db (lectura) + app.notifica (aviso) + app.redaction (scrub) +
    app.spapi.salud (constantes)."""
    fugas = _violaciones(_imports_runtime(RAIZ / "app" / "spapi" / "vigilante.py"), ("app.ads",))
    assert not fugas, f"app/spapi/vigilante.py importa app.ads directo: {fugas}"


# REPRICING 01 A.2: el motor de precios es PURO. `app/estimacion_fees.py`
# entero hace I/O (httpx, psycopg), por eso `cotizar_a_precio` vive ahi y
# `app/precio/*` NO lo importa: ni red, ni base, ni Ads/SP-API, ni la capa
# de cotizacion. El reloj tampoco entra: `hoy` y todo dato llegan como
# argumento. Si importa tipos puros de `app.estimacion_venta` (frozen,
# Decimal, sin I/O). Candado en paralelo al de `app/optimizer/*`, sin
# tocar lo existente.
PRECIO = APP / "precio"
PROHIBIDOS_PRECIO = (
    "httpx",
    "psycopg",
    "app.db",
    "app.ads",
    "app.spapi",
    "app.estimacion_fees",
    "time",
    "os",
    "random",
    "secrets",
    "importlib",
    "<import-relativo-nivel-2>",
)


def _usos_reloj(arbol: ast.AST) -> list[str]:
    """Reloj o entorno en el AST, sin importar el dueño: cualquier acceso
    a `.now`, `.utcnow` o `.today` (`dt.now()`, `datetime.datetime.now()`
    y la referencia sin llamada `reloj = dt.now` incluidos) y cualquier
    `os.environ`. Las CLASES datetime/date pueden aparecer (firman los
    argumentos de fecha); USARLAS como reloj, no. `time.time()` cae
    SOLO por el import prohibido de `time` (este candado no lo ve: `time`
    no es `.now`/`.utcnow`/`.today`). `time.*` y `os.*` caen además por
    el import prohibido (`time.monotonic`, `os.getenv` necesitan
    importarse). R4-G9: la referencia sin llamada tambien es reloj; solo
    cazar el Call dejaba escapar el alias. R4b-H2: `ast.walk` visita el
    `Call` Y su `Attribute` interno, asi que la rama del `Call` era
    redundante: una sola tupla en la rama del `Attribute`."""
    hallados: list[str] = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Attribute):
            dueno = nodo.value
            if isinstance(dueno, ast.Name) and dueno.id == "os" and nodo.attr == "environ":
                hallados.append("os.environ")
            elif nodo.attr in ("now", "utcnow", "today"):
                hallados.append(f".{nodo.attr}")
    return hallados


def _puros_precio(raiz=None):
    base = raiz or PRECIO
    return [
        p
        for p in base.rglob("*.py")
        if p.relative_to(base).as_posix() not in EXCEPCIONES_PURAS_PRECIO
    ]


# REPRICING 01 A.1: `goals_write.py` es el unico escritor de `precio_goal`
# (su candado de imports aplica `PROHIBIDOS_PRECIO` completo salvo
# `psycopg`, lo unico que la excepcion levanta; reloj/entorno e import
# dinamico los cubren `_usos_reloj` y `_usos_import_dinamico`, con una
# fuga sembrada para cada caso; su candado propio vive en
# `tests/test_precio_goals.py`). Excepcion POR NOMBRE: el `rglob` sigue
# cubriendo todo lo demas de `app/precio/`.
# REPRICING 01 A.7: `fuentes.py` es el lector de cobertura (puede `psycopg`,
# `app.precio.*`, `app.estimacion_insumos` solo `mapear_canal`, y stdlib;
# jamas red, reloj, `app.spapi.*` ni escritura: su candado propio esta al
# final del archivo). Excepcion POR NOMBRE, en paralelo a la de A.1.
# REPRICING 02 S.3: `liberaciones.py` es el unico escritor de
# `precio_compuerta_liberacion` (rol `app_admin`; puede `psycopg` y stdlib).
EXCEPCIONES_PURAS_PRECIO = (
    "goals_write.py",
    "fuentes.py",
    "corrida.py",
    "decision_io.py",
    "compuerta_io.py",
    "cambios.py",
    "reversas.py",
    "liberaciones.py",
)


def test_precio_excepcion_por_nombre():
    """A.1 + A.7 + A.5 + S.1 + S.3 + Ola E: la excepcion de pureza es una
    tupla por nombre con los modulos de IO explicitos y nada mas (`cuota.py`
    murio en S.1); quitar el `rglob` o exceptuar la carpeta la rompe."""
    assert EXCEPCIONES_PURAS_PRECIO == (
        "goals_write.py",
        "fuentes.py",
        "corrida.py",
        "decision_io.py",
        "compuerta_io.py",
        "cambios.py",
        "reversas.py",
        "liberaciones.py",
    )
    for nombre in EXCEPCIONES_PURAS_PRECIO:
        assert (PRECIO / nombre).is_file(), f"falta excepcion declarada: {nombre}"
    assert (PRECIO / "tipos.py").is_file()
    assert not (PRECIO / "cuota.py").exists()


def test_precio_puro_sin_io():
    """Ningun modulo de `app/precio/` importa I/O en runtime (rglob: un
    subpaquete anidado con IO tambien es fuga)."""
    modulos = _puros_precio()
    assert modulos, "no se encontro el motor de precios: ¿se movio app/precio/?"
    fugas = {
        p.relative_to(PRECIO).as_posix(): v
        for p in modulos
        if (v := _violaciones(_imports_runtime(p), PROHIBIDOS_PRECIO))
    }
    assert not fugas, f"app/precio debe ser PURO; imports de IO encontrados: {fugas}"


def _usos_import_dinamico(arbol: ast.AST) -> list[str]:
    """`__import__` por AST: `Name` con `id == "__import__"` o `Attribute`
    con `attr == "__import__"` (`__import__ ("httpx")` con espacio y
    `builtins.__import__("httpx")` incluidos; r6-C3: el barrido de texto
    `"__import__("` no ve el espacio)."""
    hallados: list[str] = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Name) and nodo.id == "__import__":
            hallados.append("__import__")
        elif isinstance(nodo, ast.Attribute) and nodo.attr == "__import__":
            hallados.append(f".{nodo.attr}")
    return hallados


def test_precio_sin_import_dinamico():
    """Ni `import importlib` ni `__import__("...")` en `app/precio/*`.

    R5-J5: el import dinámico no produce nodos de import y el candado
    de `test_precio_puro_sin_io` no lo ve (`importlib` sí cae por
    `PROHIBIDOS_PRECIO`; `__import__` por este detector AST).
    Precedente: el candado de `snapshot_listas` en este mismo archivo.
    """
    modulos = _puros_precio()
    assert modulos, "no se encontro el motor de precios: ¿se movio app/precio/?"
    fugas = {
        p.relative_to(PRECIO).as_posix(): v
        for p in modulos
        if (v := _usos_import_dinamico(ast.parse(p.read_text(encoding="utf-8"))))
    }
    assert not fugas, f"app/precio usa import dinamico: {fugas}"


def test_precio_frontera_caza_importlib_dinamico(tmp_path, monkeypatch):
    """R5-J5, fuga sembrada: `importlib.import_module("psycopg")` dispara
    el candado de imports."""
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "dyn.py").write_text(
        'import importlib\nx = importlib.import_module("psycopg")\n', encoding="utf-8"
    )
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="dyn.py"):
        test_precio_puro_sin_io()


@pytest.mark.parametrize(
    "cuerpo",
    [
        'x = __import__("httpx")\n',
        'x = __import__ ("httpx")\n',
        'import builtins\nx = builtins.__import__("httpx")\n',
    ],
)
def test_precio_frontera_caza_dunder_import(tmp_path, monkeypatch, cuerpo):
    """R5-J5, fuga sembrada: `__import__("httpx")` dispara el detector
    (r6-C3: también con espacio y por atributo)."""
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "dyn.py").write_text(cuerpo, encoding="utf-8")
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="dyn.py"):
        test_precio_sin_import_dinamico()


def test_precio_sin_reloj_ni_entorno():
    """`hoy` entra como argumento: ni datetime.now, ni date.today, ni
    time.time, ni os.environ en el AST de `app/precio/*`."""
    modulos = _puros_precio()
    assert modulos, "no se encontro el motor de precios: ¿se movio app/precio/?"
    fugas = {
        p.relative_to(PRECIO).as_posix(): v
        for p in modulos
        if (v := _usos_reloj(ast.parse(p.read_text(encoding="utf-8"))))
    }
    assert not fugas, f"app/precio lee reloj o entorno: {fugas}"


def test_precio_frontera_caza_fuga_en_subpaquete(tmp_path, monkeypatch):
    """Fuga sembrada: un `sub/fuga.py` con `import httpx` hace fallar el
    candado con el nombre del archivo."""

    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "fuga.py").write_text("import httpx\n", encoding="utf-8")
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="sub/fuga.py"):
        test_precio_puro_sin_io()


def test_precio_init_tambien_se_escanea(tmp_path, monkeypatch):
    """r1-B5: una fuga en `__init__.py` también dispara el candado."""

    (tmp_path / "__init__.py").write_text("import httpx\n", encoding="utf-8")
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="__init__.py"):
        test_precio_puro_sin_io()


_ADAPTADORES_PRECIO = ("app.spapi.precio_mercado", "app.meli.precio_mercado")


def _importadores_de_adaptadores(raiz: Path) -> dict[str, set[str]]:
    """Archivos de `app/` (fuera de precio_mercados) que importan un
    adaptador de plataforma del motor de precios."""
    fugas: dict[str, set[str]] = {}
    for ruta in sorted(raiz.rglob("*.py")):
        posix = ruta.relative_to(raiz).as_posix()
        if posix == "precio_mercados.py":
            continue
        hallados = {
            adaptador for adaptador in _ADAPTADORES_PRECIO if adaptador in _imports_runtime(ruta)
        }
        if hallados:
            fugas[posix] = hallados
    return fugas


def test_precio_mercados_es_el_unico_importador_de_los_adaptadores():
    """REPRICING 02 0.a: `app/precio_mercados.py` es la raiz de composicion,
    el UNICO modulo que conoce a los dos adaptadores de plataforma. Todo lo
    demas abre su mercado con `precio_mercados.abrir`."""
    fugas = _importadores_de_adaptadores(APP)
    assert not fugas, f"modulos que importan adaptadores directamente: {fugas}"


def test_candado_precio_mercados_caza_fuga_sembrada(tmp_path):
    """REPRICING 02 0.a, fuga sembrada: un modulo cualquiera que importe un
    adaptador aparece nombrado por el candado."""
    (tmp_path / "fuga_corrida.py").write_text(
        "from app.meli.precio_mercado import MercadoMeli  # fuga\n",
        encoding="utf-8",
    )
    fugas = _importadores_de_adaptadores(tmp_path)
    assert fugas == {"fuga_corrida.py": {"app.meli.precio_mercado"}}


def test_precio_frontera_caza_reloj_con_alias(tmp_path, monkeypatch):
    """r1-B5, fuga sembrada de reloj: `from datetime import datetime as dt`
    + `dt.now()` hace fallar el candado con el nombre del archivo."""

    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "reloj.py").write_text(
        "from datetime import datetime as dt\nx = dt.now()\n", encoding="utf-8"
    )
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="sub/reloj.py"):
        test_precio_sin_reloj_ni_entorno()


@pytest.mark.parametrize(
    "cuerpo",
    [
        "import os\n",
        "import time\n",
        "import random\n",
        "import secrets\n",
        "from os import getenv\n",
    ],
)
def test_precio_frontera_caza_imports_de_reloj_entorno_azar(tmp_path, monkeypatch, cuerpo):
    """r2-A4: cada import prohibido hace fallar el candado con el nombre
    del archivo (reemplaza al test tautológico que solo miraba la
    constante)."""

    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "fuga.py").write_text(cuerpo, encoding="utf-8")
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="sub/fuga.py"):
        test_precio_puro_sin_io()


def test_r4_g9_reloj_caza_acceso_sin_llamada(tmp_path, monkeypatch):
    """r4-G9: `reloj = dt.now` (referencia sin llamar) también dispara."""
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "reloj.py").write_text(
        "from datetime import datetime as dt\nreloj = dt.now\n", encoding="utf-8"
    )
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="sub/reloj.py"):
        test_precio_sin_reloj_ni_entorno()


@pytest.mark.parametrize(
    "cuerpo",
    [
        "from datetime import datetime as dt\nx = dt.now()\n",
        "from datetime import datetime as dt\nx = dt.utcnow()\n",
        "from datetime import date as d\nx = d.today()\n",
    ],
)
def test_precio_frontera_caza_reloj_en_todas_sus_formas(tmp_path, monkeypatch, cuerpo):
    """r2-A4: `now`, `utcnow` y `today` caen sea quien sea el dueño."""

    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "reloj.py").write_text(cuerpo, encoding="utf-8")
    monkeypatch.setattr("test_architecture.PRECIO", tmp_path)
    with pytest.raises(AssertionError, match="sub/reloj.py"):
        test_precio_sin_reloj_ni_entorno()


# REPRICING 01 A.3 (carril C): candados del cliente de escritura SP-API.
# Solo se AGREGA al final (el carril B tambien toca este archivo).


def _sin_comentario(linea: str) -> str:
    """Corta el comentario (`#` fuera de cadenas, r6-C3): los comentarios
    no ejecutan y un `PATCH` en ellos no es escritura."""
    comilla = None
    i = 0
    while i < len(linea):
        c = linea[i]
        if comilla is not None:
            if c == "\\":
                i += 2
                continue
            if c == comilla:
                comilla = None
        elif c in ("'", '"'):
            comilla = c
        elif c == "#":
            return linea[:i]
        i += 1
    return linea


def _fugas_patch_crudos(raiz_app, raiz_tools):
    """Archivos que escriben a Listings fuera de `app/spapi/write_client.py`.

    Candado de deriva accidental, no prueba exhaustiva: caza por linea
    (sin comentarios) `httpx.patch` / `.patch(` / `request("PATCH"` (con
    o sin espacio tras el paréntesis) / `method="PATCH"` crudos, o el
    prefijo `/listings/2021-08-01/items` junto a una llamada ejecutable
    `httpx.patch(...)` en la misma linea. Un verbo en variable o
    construido por partes escapa. `precio_write.py` nombra el prefijo
    solo para el `error_code` (sin llamada en esa linea) y por eso no
    dispara.
    """
    import re

    llamada = re.compile(r"httpx\s*\.\s*patch\s*\(")
    fugas = []
    for base in (raiz_app, raiz_tools):
        for p in sorted(base.rglob("*.py")):
            try:
                rel = p.relative_to(RAIZ).as_posix()
            except ValueError:
                rel = p.name  # fuga sembrada bajo tmp_path
            if rel == "app/spapi/write_client.py":
                continue
            try:
                lineas = p.read_text(encoding="utf-8").splitlines()
            except OSError:
                # r6-C2: lo ilegible no es cobertura aparente: cuenta
                # como fuga con su nombre, nunca se salta en silencio.
                fugas.append(f"{rel}:ilegible")
                continue
            for n, linea in enumerate(lineas, start=1):
                codigo = _sin_comentario(linea)
                sin_espacios = codigo.replace(" ", "")
                if (
                    "httpx.patch" in codigo
                    or ".patch(" in codigo
                    or 'request("PATCH"' in sin_espacios
                    or "request('PATCH'" in sin_espacios
                    or 'method="PATCH"' in sin_espacios
                    or "method='PATCH'" in sin_espacios
                    or ("/listings/2021-08-01/items" in codigo and llamada.search(codigo))
                ):
                    fugas.append(f"{rel}:{n}")
    return fugas


def test_precio_write_sin_patch_crudo():
    """A.3: el unico PATCH a Listings sale de `app/spapi/write_client.py`
    (AC9: `httpx.patch` con la ruta de listings fuera de el hace fallar)."""
    fugas = _fugas_patch_crudos(APP, RAIZ / "tools")
    assert not fugas, f"PATCH crudo a Listings fuera del write client: {fugas}"


def test_precio_write_frontera_caza_patch_crudo(tmp_path):
    """Fuga sembrada: `httpx.patch` con la ruta de listings dispara."""
    (tmp_path / "fuga.py").write_text(
        'import httpx\nhttpx.patch("/listings/2021-08-01/items/X/S", json={})\n',
        encoding="utf-8",
    )
    fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    assert any("fuga.py" in f for f in fugas)


def test_precio_write_frontera_caza_prefijo_con_llamada_con_espacios(tmp_path):
    """Fuga sembrada: el prefijo con llamada ejecutable dispara aun con espacios."""
    (tmp_path / "fuga.py").write_text(
        'httpx . patch ("/listings/2021-08-01/items/X/S")\n', encoding="utf-8"
    )
    fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    assert any("fuga.py" in f for f in fugas)


def test_precio_write_frontera_caza_formas_con_espacio(tmp_path):
    """Fuga sembrada: `request( "PATCH"` y `method="PATCH"` disparan."""
    (tmp_path / "fuga.py").write_text(
        'client.request( "PATCH", url)\nclient.request(method="PATCH", url=url)\n',
        encoding="utf-8",
    )
    fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    lineas = {f.split(":")[1] for f in fugas if "fuga.py" in f}
    assert lineas == {"1", "2"}


# Quien puede importar el cliente de ESCRITURA SP-API: solo su modulo de
# escritura. Crecer la allowlist exige editar este archivo = decision
# visible en diff y review (mismo trato que PERMITIDOS_IMPORTAR_ADS_WRITE).
PERMITIDOS_IMPORTAR_SPAPI_WRITE = {
    "app/spapi/precio_write.py": (
        "escritor de precios (A.3): el dueno legitimo del PATCH a Listings;"
        " el tool llega por el, nunca directo"
    ),
    "app/spapi/precio_mercado.py": (
        "REPRICING 02 0.b: el adaptador valida la ruta del PATCH antes del"
        " INSERT (r1-A2) y arma el escritor via `precio_write`; nunca PATCH directo"
    ),
    "app/promos/amazon_escritura.py": (
        "PROMOCIONES 01 P7: unico armador del merge de precio rebajado y de su"
        " reversa; manda por `SpapiWriteClient` (misma puerta sellada) y clasifica"
        " el acuse; nunca hace PATCH directo"
    ),
}


def _importadores_spapi_write(raiz_app, raiz_tools):
    import ast

    importadores = set()
    for base in (raiz_app, raiz_tools):
        for p in base.rglob("*.py"):
            if "app.spapi.write_client" in _imports_runtime(p):
                importadores.add(p)
                continue
            # Nivel 1: `from .write_client import …` / `from . import
            # write_client`: el importador legitimo es hermano en
            # `app/spapi/` y la forma relativa es la natural de saltarse el
            # candado. Conservador: cualquier nivel 1 a `write_client` en el
            # arbol escaneado se resuelve a `app.spapi.write_client` (es el
            # unico `write_client` del repo).
            try:
                arbol = ast.parse(p.read_text(encoding="utf-8"))
            except (OSError, SyntaxError):
                continue
            # r6-C4: como `_imports_runtime`, los relativos bajo
            # TYPE_CHECKING no corren en runtime y no son fuga.
            for nodo in _nodos_runtime(arbol):
                if not (isinstance(nodo, ast.ImportFrom) and nodo.level == 1):
                    continue
                if (nodo.module or "").split(".")[0] == "write_client" or any(
                    alias.name == "write_client" for alias in nodo.names
                ):
                    importadores.add(p)
                    break
    return importadores


def test_imports_del_spapi_write_client_acotados():
    """Nadie fuera de la allowlist importa `app.spapi.write_client`."""
    importadores = {
        p.relative_to(RAIZ).as_posix() for p in _importadores_spapi_write(APP, RAIZ / "tools")
    }
    ilegales = importadores - set(PERMITIDOS_IMPORTAR_SPAPI_WRITE)
    assert not ilegales, (
        f"modulos que importan app.spapi.write_client sin estar en la allowlist: {sorted(ilegales)}"
    )
    for rel, razon in PERMITIDOS_IMPORTAR_SPAPI_WRITE.items():
        assert razon.strip(), f"entrada de allowlist sin razon escrita: {rel}"


def test_imports_spapi_write_frontera_caza_import_extra(tmp_path):
    """Fuga sembrada: un importador fuera de la allowlist se detecta."""
    fuga = tmp_path / "otro.py"
    fuga.write_text("from app.spapi.write_client import SpapiWriteClient\n", encoding="utf-8")
    importadores = _importadores_spapi_write(tmp_path, tmp_path)
    assert {p.name for p in importadores} == {"otro.py"}
    assert "otro.py" not in PERMITIDOS_IMPORTAR_SPAPI_WRITE


def _importadores_dinamicos_spapi_write(raiz_app, raiz_tools):
    """Módulos que nombran `app.spapi.write_client` junto a un import dinámico.

    Cierre del hueco AST (mismo trato que `snapshot_listas`): `__import__(`
    e `import_module(` no producen nodos de import y el candado de arriba
    no los ve. Hoy nadie en `app/` ni `tools/` usa imports dinámicos.
    """
    dinamicos = set()
    for base in (raiz_app, raiz_tools):
        for p in base.rglob("*.py"):
            try:
                fuente = p.read_text(encoding="utf-8")
            except OSError:
                # r6-C2: lo ilegible cuenta como fuga (ver arriba).
                dinamicos.add(p)
                continue
            if ("app.spapi.write_client" in fuente or ".write_client" in fuente) and (
                "__import__(" in fuente or "import_module(" in fuente
            ):
                dinamicos.add(p)
    return dinamicos


def test_imports_spapi_write_sin_import_dinamico():
    """Nadie llega a `app.spapi.write_client` por import dinámico."""
    dinamicos = {
        p.relative_to(RAIZ).as_posix()
        for p in _importadores_dinamicos_spapi_write(APP, RAIZ / "tools")
    }
    assert not dinamicos, (
        f"modulos que nombran app.spapi.write_client junto a un import dinamico:"
        f" {sorted(dinamicos)}"
    )


def test_imports_spapi_write_frontera_caza_import_dinamico(tmp_path):
    """Fuga sembrada: el import dinámico de write_client se detecta."""
    fuga = tmp_path / "otro.py"
    fuga.write_text('mod = __import__("app.spapi.write_client")\n', encoding="utf-8")
    dinamicos = _importadores_dinamicos_spapi_write(tmp_path, tmp_path)
    assert {p.name for p in dinamicos} == {"otro.py"}


def test_imports_spapi_write_frontera_caza_nivel_1(tmp_path):
    """Fuga sembrada: `from .write_client import …` se resuelve al absoluto."""
    fuga = tmp_path / "hermano.py"
    fuga.write_text("from .write_client import SpapiWriteClient\n", encoding="utf-8")
    importadores = _importadores_spapi_write(tmp_path, tmp_path)
    assert {p.name for p in importadores} == {"hermano.py"}


def test_imports_spapi_write_frontera_caza_dinamico_relativo(tmp_path):
    """Fuga sembrada: `import_module(".write_client", "app.spapi")` se detecta."""
    fuga = tmp_path / "otro.py"
    fuga.write_text(
        'import importlib\nmod = importlib.import_module(".write_client", "app.spapi")\n',
        encoding="utf-8",
    )
    dinamicos = _importadores_dinamicos_spapi_write(tmp_path, tmp_path)
    assert {p.name for p in dinamicos} == {"otro.py"}


# REPRICING 02 S.5: `tools/precio_reversa.py` es un despachador delgado
# (argparse -> `Seleccion` -> `cambios.planear_reversa` /
# `cambios.revertir_lote`) que recibe el mercado de
# `precio_mercados.abrir`: no importa `app.spapi.*` ni `httpx`. Los
# clientes reales salen de `app.cli._clientes_precio`.
ALLOWLIST_IMPORTS_PRECIO_REVERSA = frozenset(
    {
        "__future__",
        "__future__.annotations",
        "app.ceremonia",
        "app.ceremonia.ErrorCeremonia",
        "app.ceremonia.valida_ceremonia",
        "app.cli",
        "app.cli._clientes_precio",
        "app.db",
        "app.db.OrbitDbError",
        "app.db.connect",
        "app.precio",
        "app.precio.cambios",
        "app.precio_mercados",
        "argparse",
        "datetime",
        "datetime.date",
        "os",
        "socket",
        "sys",
    }
)


def test_tool_precio_reversa_solo_importa_despachador():
    """REPRICING 02 S.5: `tools/precio_reversa.py` es despachador: sus
    imports son subconjunto de la allowlist y nunca `app.spapi.*` (el
    mercado llega de `precio_mercados.abrir`)."""
    imp = _imports_runtime(RAIZ / "tools" / "precio_reversa.py")
    extras = imp - ALLOWLIST_IMPORTS_PRECIO_REVERSA
    assert not extras, (
        f"tools/precio_reversa.py importa por fuera de la allowlist: {sorted(extras)} — "
        "ampliar exige editar tests/test_architecture.py a proposito"
    )
    assert not [i for i in imp if i == "app.spapi" or i.startswith("app.spapi.")]


def test_tool_precio_reversa_frontera_caza_spapi(tmp_path):
    """Fuga sembrada: si el tool importara `app.spapi.*`, la allowlist
    (subconjunto) lo detecta con el import de mas identificado."""
    fuente = (RAIZ / "tools" / "precio_reversa.py").read_text(encoding="utf-8")
    fuga = tmp_path / "precio_reversa_fuga.py"
    fuga.write_text(fuente + "from app.spapi.client import SpapiClient\n", encoding="utf-8")
    imp = _imports_runtime(fuga)
    assert "app.spapi.client" in _violaciones(imp, ("app.spapi.client",))
    extras = imp - ALLOWLIST_IMPORTS_PRECIO_REVERSA
    assert "app.spapi.client" in extras


# ---------------------------------------------------------- r6-C2 ilegible es fuga


def test_precio_write_frontera_ilegible_cuenta_como_fuga(tmp_path):
    """r6-C2: un .py ilegible no es cobertura aparente: cuenta como fuga."""
    p = tmp_path / "ilegible.py"
    p.write_text("x = 1\n", encoding="utf-8")
    if not hacer_ilegible(p):
        pytest.skip("el OS no soporta archivos ilegibles")
    try:
        fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    finally:
        hacer_legible(p)
    assert any("ilegible.py" in f for f in fugas)


def test_imports_spapi_write_frontera_ilegible_cuenta_como_fuga(tmp_path):
    """r6-C2: un .py ilegible cuenta como fuga tambien en dinamicos."""
    p = tmp_path / "ilegible.py"
    p.write_text("x = 1\n", encoding="utf-8")
    if not hacer_ilegible(p):
        pytest.skip("el OS no soporta archivos ilegibles")
    try:
        dinamicos = _importadores_dinamicos_spapi_write(tmp_path, tmp_path)
    finally:
        hacer_legible(p)
    assert {x.name for x in dinamicos} == {"ilegible.py"}


def test_sin_chmod_crudo_en_tests():
    """Todo 0o000 en tests pasa por tests.util_fs (sonda de capacidad).

    `chmod 0o000` no quita lectura en Windows: el que lo use directo
    mete un fallo atado al OS. La unica excepcion es util_fs.py.
    """
    mal = [
        p.name
        for p in (RAIZ / "tests").glob("test_*.py")
        if re.search(r"\bchmod\s*\([^)]*0o000", p.read_text(encoding="utf-8"))
    ]
    assert not mal, f"0o000 directo en tests (usa tests.util_fs): {mal}"


# ---------------------------------------------------------- r6-C3 comentarios no ejecutan


def test_precio_write_frontera_comentario_con_patch_no_es_fuga(tmp_path):
    """r6-C3: PATCH en comentario (aun junto al prefijo) no es escritura."""
    (tmp_path / "notas.py").write_text(
        'RUTA = "/listings/2021-08-01/items"  # PATCH\n# PATCH "/listings/2021-08-01/items"\n',
        encoding="utf-8",
    )
    assert _fugas_patch_crudos(tmp_path, tmp_path) == []


def test_r1bis_s3_comentario_con_llamada_patch_no_es_fuga(tmp_path):
    """R.1 bis S3: `httpx.patch(` / `.patch(` en comentario no es fuga.

    Con fuga real sembrada al lado: la ausencia se afirma junto a la
    presencia (si el candado dejara de cazar, este test tambien cae).
    """
    (tmp_path / "notas.py").write_text(
        "# httpx.patch('/listings/2021-08-01/items/X')\n"
        "x = 1  # cliente.patch('/listings/2021-08-01/items/Y')\n",
        encoding="utf-8",
    )
    (tmp_path / "fuga.py").write_text(
        "import httpx\nhttpx.patch('/listings/2021-08-01/items/Z', json={})\n",
        encoding="utf-8",
    )
    fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    assert not any("notas.py" in f for f in fugas)
    assert any("fuga.py" in f for f in fugas)


def test_precio_write_frontera_caza_llamada_ejecutable_con_prefijo(tmp_path):
    """r6-C3: la frontera del prefijo es la llamada ejecutable."""
    (tmp_path / "fuga.py").write_text(
        'import httpx\nhttpx.patch("/listings/2021-08-01/items/X/S", json={})\n',
        encoding="utf-8",
    )
    fugas = _fugas_patch_crudos(tmp_path, tmp_path)
    assert any("fuga.py" in f for f in fugas)


# ---------------------------------------------------------- r6-C4 TYPE_CHECKING en relativos


def test_imports_spapi_write_frontera_type_checking_relativo_no_es_fuga(tmp_path):
    """r6-C4: `from .write_client` bajo TYPE_CHECKING no corre en runtime."""
    (tmp_path / "hermano.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from .write_client import SpapiWriteClient\n",
        encoding="utf-8",
    )
    assert _importadores_spapi_write(tmp_path, tmp_path) == set()


# ---------------------------------------------------------------------------
# REPRICING 01 A.1: un solo escritor de `precio_goal`.
#
# `app/precio/goals_write.py` es el unico que escribe `precio_goal`
# (INSERT al sembrar, UPDATE de `valid_to` al cerrar; el trigger ya rechaza
# cualquier otro UPDATE). `tools/precio_goal.py` despacha, jamas SQL crudo
# (las lecturas con SELECT si pueden: SELECT no es escritura). En paralelo
# a `_IDENT_GOAL`/`_SQL_UPDATE_GOAL` de `ads_optimizer_goal`, sin tocarlos.
# ---------------------------------------------------------------------------
_IDENT_PRECIO_GOAL = r'(?:"?\w+"?\.)?"?precio_goal"?'
_SQL_UPDATE_PRECIO_GOAL = rf"UPDATE\s+{_IDENT_PRECIO_GOAL}"
_SQL_INSERT_PRECIO_GOAL = rf"INSERT\s+INTO\s+{_IDENT_PRECIO_GOAL}"
_PATRON_UPDATE_PRECIO_GOAL = re.compile(_SQL_UPDATE_PRECIO_GOAL, re.IGNORECASE)
_PATRON_INSERT_PRECIO_GOAL = re.compile(_SQL_INSERT_PRECIO_GOAL, re.IGNORECASE)


def _escritores_crudos_precio_goal(raiz: Path) -> list[str]:
    """Escritores crudos de `precio_goal` bajo `<raiz>/tools/` (UPDATE o
    INSERT del patron compilado): el escaneo que el candado usa sobre el
    repo real, extraido para probarlo con fuga sembrada."""
    return sorted(
        p.relative_to(raiz).as_posix()
        for p in (raiz / "tools").rglob("*.py")
        if _PATRON_UPDATE_PRECIO_GOAL.search(p.read_text(encoding="utf-8"))
        or _PATRON_INSERT_PRECIO_GOAL.search(p.read_text(encoding="utf-8"))
    )


def _escritores_app_precio_goal() -> list[str]:
    """Modulos de `app/` con UPDATE o INSERT crudo de `precio_goal`."""
    return sorted(
        p.relative_to(RAIZ).as_posix()
        for p in APP.rglob("*.py")
        if _PATRON_UPDATE_PRECIO_GOAL.search(p.read_text(encoding="utf-8"))
        or _PATRON_INSERT_PRECIO_GOAL.search(p.read_text(encoding="utf-8"))
    )


def test_escritura_precio_goal_vive_solo_en_goals_write():
    """Candado de camino unico de goals de precio (A.1): solo
    `app/precio/goals_write.py` trae UPDATE o INSERT de `precio_goal`, y
    NINGUN tool trae SQL crudo de escritura (despachan a `goals_write`)."""
    assert _escritores_app_precio_goal() == ["app/precio/goals_write.py"]
    assert _escritores_crudos_precio_goal(RAIZ) == []


def test_candado_precio_goal_caza_update_crudo_en_tools(tmp_path):
    """A.1, fuga sembrada: la copia del tool con un `UPDATE precio_goal`
    crudo aparece listada por el helper (el detector muerde)."""
    tools = tmp_path / "tools"
    tools.mkdir()
    fuga = '\n# fuga sembrada (A.1):\n_FUGA = "UPDATE precio_goal SET x = 1"\n'
    (tools / "precio_goal.py").write_text(
        (RAIZ / "tools" / "precio_goal.py").read_text(encoding="utf-8") + fuga,
        encoding="utf-8",
    )
    assert _escritores_crudos_precio_goal(tmp_path) == ["tools/precio_goal.py"]


def test_patrones_precio_goal_resisten_case_y_whitespace():
    """A.1: `uPdAtE\\n\\tprecio_goal` DETECTA; esquema o comillas tambien;
    la mencion benigna sin verbo SQL no dispara."""
    assert _PATRON_UPDATE_PRECIO_GOAL.search("uPdAtE\n\tprecio_goal")
    assert _PATRON_UPDATE_PRECIO_GOAL.search("UPDATE public.precio_goal SET x = 1")
    assert _PATRON_INSERT_PRECIO_GOAL.search('INSERT INTO "precio_goal" (a)')
    benigno = "el UNICO camino de escritura de precio_goal (A.1)"
    assert not _PATRON_UPDATE_PRECIO_GOAL.search(benigno)
    assert not _PATRON_INSERT_PRECIO_GOAL.search(benigno)


# ---------------------------------------------------------------------------
# REPRICING 01 A.7: candado propio de `fuentes.py` (lector de cobertura).
#
# Solo `psycopg`, `app.precio.*`, stdlib, y de `app.estimacion_insumos`
# UNICAMENTE `from app.estimacion_insumos import mapear_canal` (ahi vive
# ese simbolo; el modulo entero trae escritura y no entra). Jamas red,
# reloj, entorno, import dinamico (relativo incluido), `app.spapi.*` ni
# escritura (el patron corre SOLO sobre las constantes de texto del
# modulo, recorridas con `ast`: ahi vive el SQL; multilinea, con todos
# los verbos). r1: la excepcion por nombre solo levanta la prohibicion
# de imports de I/O (`psycopg`); el resto lo recupera este candado (G1).
# r2-G5: el candado de imports de `fuentes.py` aplica `PROHIBIDOS_PRECIO`
# completo (`os`, `time`, `importlib`, `random`, `secrets` y el resto de
# la lista), salvo `psycopg`, que es lo unico que la excepcion levanta.
# `datetime` sigue permitido para `date`/`UTC`, pero `date.today()`,
# `datetime.now()` y compania los caza el detector de reloj.
# ---------------------------------------------------------------------------
_PATRON_ESCRITURA_FUENTES = re.compile(
    r"\b(INSERT\s+INTO|UPDATE\s+|DELETE\s+FROM|TRUNCATE\s+|COPY\s+|DROP\s+"
    r"|ALTER\s+|MERGE\s+|CREATE\s+)",
    re.IGNORECASE,
)


# r2-G5: `PROHIBIDOS_PRECIO` completo salvo `psycopg` (lo unico que la
# excepcion de A.7 levanta); el resto de stdlib y `app.precio.*` siguen
# permitidos. El apareo es exacto o por prefijo punteado (`os.getenv`
# cae por `os`; `app.db.x` por `app.db`).
_PROHIBIDOS_IMPORTS_FUENTES = tuple(e for e in PROHIBIDOS_PRECIO if e != "psycopg")


def _import_prohibido_fuentes(nombre: str) -> bool:
    return any(
        nombre == entrada or nombre.startswith(f"{entrada}.")
        for entrada in _PROHIBIDOS_IMPORTS_FUENTES
        if not entrada.startswith("<")
    )


def _fugas_imports_fuentes(path: Path) -> list[str]:
    import sys as _sys

    def _permitido(nombre: str) -> bool:
        return (
            nombre.split(".")[0] in _sys.stdlib_module_names
            or nombre == "psycopg"
            or nombre.startswith(("psycopg.", "app.precio."))
        )

    arbol = ast.parse(path.read_text(encoding="utf-8"))
    fugas: list[str] = []

    def _visitar(nodos: list) -> None:
        for nodo in nodos:
            if _es_bloque_type_checking(nodo):
                continue
            if isinstance(nodo, ast.Import):
                for alias in nodo.names:
                    if _import_prohibido_fuentes(alias.name) or not _permitido(alias.name):
                        fugas.append(alias.name)
            elif isinstance(nodo, ast.ImportFrom):
                if nodo.level:
                    fugas.append(f"<relativo-nivel-{nodo.level}>")
                elif nodo.module == "app.estimacion_insumos":
                    if sorted(a.name for a in nodo.names) != ["mapear_canal"]:
                        fugas.append(
                            "app.estimacion_insumos:" + ",".join(sorted(a.name for a in nodo.names))
                        )
                elif nodo.module:
                    candidatos = [nodo.module] + [f"{nodo.module}.{a.name}" for a in nodo.names]
                    for candidato in candidatos:
                        if _import_prohibido_fuentes(candidato) or not _permitido(candidato):
                            fugas.append(candidato)
            else:
                _visitar(list(ast.iter_child_nodes(nodo)))

    _visitar(arbol.body)
    return sorted(set(fugas))


def _textos_constantes_fuentes(path: Path) -> list[str]:
    """Solo las constantes de texto del modulo (r2-G7: ahi vive el SQL;
    comentarios e imports quedan fuera del patron de escritura)."""
    arbol = ast.parse(path.read_text(encoding="utf-8"))
    return [
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str)
    ]


def _escritura_en_fuentes(path: Path) -> list[str]:
    return [
        m.group(0).strip()[:80]
        for texto in _textos_constantes_fuentes(path)
        for m in _PATRON_ESCRITURA_FUENTES.finditer(texto)
    ]


def test_fuentes_solo_importa_permitido():
    """A.7: `fuentes.py` no trae red, `app.spapi.*` ni nada fuera de la
    lista (el detector muerde: ver fugas sembradas)."""
    assert _fugas_imports_fuentes(PRECIO / "fuentes.py") == []


def test_candado_imports_fuentes_caza_fuga_sembrada(tmp_path):
    """A.7, fuga sembrada: la copia con `import httpx` aparece listada."""
    (tmp_path / "fuentes.py").write_text(
        (PRECIO / "fuentes.py").read_text(encoding="utf-8") + "\nimport httpx  # fuga\n",
        encoding="utf-8",
    )
    assert _fugas_imports_fuentes(tmp_path / "fuentes.py") == ["httpx"]


def test_candado_imports_fuentes_solo_mapear_canal(tmp_path):
    """A.7 r1-G3, fuga sembrada: otro simbolo de `app.estimacion_insumos`
    aparece listado (el modulo entero no entra)."""
    (tmp_path / "fuentes.py").write_text(
        (PRECIO / "fuentes.py").read_text(encoding="utf-8")
        + "\nfrom app.estimacion_insumos import persistir_oferta_observation  # fuga\n",
        encoding="utf-8",
    )
    assert _fugas_imports_fuentes(tmp_path / "fuentes.py") == [
        "app.estimacion_insumos:persistir_oferta_observation"
    ]


def test_candado_imports_fuentes_caza_relativo(tmp_path):
    """A.7 r1-G4, fuga sembrada: un import relativo aparece listado
    (`_imports_runtime` no lo ve)."""
    (tmp_path / "fuentes.py").write_text(
        (PRECIO / "fuentes.py").read_text(encoding="utf-8")
        + "\nfrom .hermano import cosa  # fuga\n",
        encoding="utf-8",
    )
    assert _fugas_imports_fuentes(tmp_path / "fuentes.py") == ["<relativo-nivel-1>"]


def test_fuentes_sin_reloj_ni_entorno_ni_dinamico():
    """A.7 r1-G1: la excepcion por nombre no ampara reloj, entorno ni
    import dinamico en `fuentes.py` (los detectores generales no lo
    cubren: sale exceptuado del `rglob`)."""
    arbol = ast.parse((PRECIO / "fuentes.py").read_text(encoding="utf-8"))
    assert _usos_reloj(arbol) == []
    assert _usos_import_dinamico(arbol) == []


def test_candado_reloj_fuentes_caza_fuga_sembrada(tmp_path):
    """A.7 r1-G1, fuga sembrada: `date.today()` en la copia sale rojo."""
    (tmp_path / "fuentes.py").write_text(
        (PRECIO / "fuentes.py").read_text(encoding="utf-8") + "\nprint(date.today())  # fuga\n",
        encoding="utf-8",
    )
    arbol = ast.parse((tmp_path / "fuentes.py").read_text(encoding="utf-8"))
    assert _usos_reloj(arbol) == [".today"]


def _fuentes_mas(extra: str, tmp_path: Path) -> Path:
    """Copia de `fuentes.py` en `tmp_path` con `extra` al final (fuga)."""
    destino = tmp_path / "fuentes.py"
    destino.write_text(
        (PRECIO / "fuentes.py").read_text(encoding="utf-8") + "\n" + extra + "\n",
        encoding="utf-8",
    )
    return destino


def test_candado_imports_fuentes_caza_import_time(tmp_path):
    """A.7 r2-G5/G6, fuga sembrada: `import time` + `time.time()` sale rojo."""
    copia = _fuentes_mas("import time\n\n_huella = time.time()  # fuga\n", tmp_path)
    assert _fugas_imports_fuentes(copia) != []


def test_candado_imports_fuentes_caza_from_os_getenv(tmp_path):
    """A.7 r2-G5/G6, fuga sembrada: `from os import getenv` sale rojo."""
    copia = _fuentes_mas("from os import getenv\n\n_ajuste = getenv  # fuga\n", tmp_path)
    assert _fugas_imports_fuentes(copia) != []


def test_candado_reloj_fuentes_caza_os_environ(tmp_path):
    """A.7 r2-G6, fuga sembrada: `os.environ[...]` sale rojo (reloj/entorno)."""
    copia = _fuentes_mas('_ajuste = os.environ["X"]  # fuga\n', tmp_path)
    arbol = ast.parse(copia.read_text(encoding="utf-8"))
    assert _usos_reloj(arbol) != []


def test_candado_imports_fuentes_caza_importlib(tmp_path):
    """A.7 r2-G5/G6, fuga sembrada: `import importlib` + uso sale rojo."""
    copia = _fuentes_mas(
        'import importlib\n\n_mod = importlib.import_module("x")  # fuga\n', tmp_path
    )
    assert _fugas_imports_fuentes(copia) != []


def test_candado_dinamico_fuentes_caza_dunder_import(tmp_path):
    """A.7 r2-G6, fuga sembrada: `__import__("httpx")` sale rojo."""
    copia = _fuentes_mas('_mod = __import__("httpx")  # fuga\n', tmp_path)
    arbol = ast.parse(copia.read_text(encoding="utf-8"))
    assert _usos_import_dinamico(arbol) != []


def test_fuentes_solo_select():
    """A.7 r3-CR3: candado lexico complementario de `fuentes.py` (cero
    verbos de escritura en las constantes de texto, multilinea incluidos;
    no ve `CALL`/`DO` ni funciones con efectos dentro de un `SELECT`). La
    garantia de solo lectura es el rol `app_read`: ver
    `test_app_read_no_escribe_tablas_de_fuentes` en
    `tests/test_precio_cobertura.py`."""
    assert _escritura_en_fuentes(PRECIO / "fuentes.py") == []


def test_candado_select_fuentes_caza_fugas_sembradas(tmp_path):
    """A.7 r1-G2, fugas sembradas: `INSERT` partido en dos lineas y
    `TRUNCATE` aparecen listados."""
    # r2-G7: secuencia escapada (el archivo debe parsear; el VALOR
    # decodificado conserva el salto y el `\s+` multilinea discrimina).
    (tmp_path / "fuga_insert.py").write_text(
        'pedido = "INSERT\\nINTO x (a)"  # fuga\n', encoding="utf-8"
    )
    # r2-G7: la fuga es una constante de texto (el patron ya no barre codigo
    # ni comentarios, y el `TRUNCATE` pelado ni siquiera parsea).
    (tmp_path / "fuga_truncate.py").write_text('sql = "TRUNCATE x"  # fuga\n', encoding="utf-8")
    assert _escritura_en_fuentes(tmp_path / "fuga_insert.py") != []
    assert _escritura_en_fuentes(tmp_path / "fuga_truncate.py") != []


def test_candado_escritura_fuentes_ignora_import_deepcopy(tmp_path):
    """A.7 r2-G7: `from copy import deepcopy` no dispara el patron (`COPY\\s+`)."""
    copia = _fuentes_mas(
        "from copy import deepcopy\n\n_clon = deepcopy({})  # no es escritura\n", tmp_path
    )
    assert _escritura_en_fuentes(copia) == []


def test_candado_escritura_fuentes_ignora_comentario(tmp_path):
    """A.7 r2-G7: un comentario con «insert into» no dispara el patron."""
    copia = _fuentes_mas("# nota: esto NO es un insert into real\n", tmp_path)
    assert _escritura_en_fuentes(copia) == []


# ---------------------------------------------------------------------------
# REPRICING 01 A.5 + REPRICING 02 S.1: candados propios de `corrida.py`.
#
# `corrida.py` puede `psycopg`, `app.precio.*`, `app.spapi.precio_write`,
# `app.estimacion_reader`, `app.estimacion_fees` (cotizar),
# `app.estimacion_venta` (DetalleFee) y `app.estimacion_insumos`
# (OfertaResuelta) mas stdlib. FORBIDDEN del brief: ni `app.apply`,
# `app.cycle`, `app.ads` ni `app.optimizer` (la moneda sin P sale de las
# observaciones, nunca de un mapa en codigo). El cubo entra inyectado
# (`limitador`, lo
# construye quien llama): ni `CuboTasa` ni literales float aqui. Jamas
# red (`httpx`), reloj (`time`, `datetime.now`), entorno (`os`),
# `importlib`, import dinamico, `app.db`, `app.ads`, `app.apply`,
# `app.cycle` ni el resto de `app.spapi.*`/`app.estimacion_*`. Escribe
# SOLO en `precio_decision`, `precio_cotizacion`, `precio_corrida` y
# `ads_optimizer_lock` (S.1 mato el cupo: `cuota.py` ya no existe y nadie
# escribe `apply_quota_state` desde el motor de precios).
# El cubo lo construye quien llama
# (CLI/tests) y entra inyectado como `limitador`: `corrida.py` no importa
# `CuboTasa` ni trae literales float (el 0.5/s de Pricing vive en el CLI).
# ---------------------------------------------------------------------------

_PERMITIDOS_CORRIDA = (
    "psycopg",
    "app.lock",  # Ola B1: modulo hoja unico del claim/advisory sobre ads_optimizer_lock
    "app.precio.",
    "app.redaction",  # r2: hoja stdlib, solo `scrub` para errores del log y del gancho
    "app.estimacion_reader",
    "app.estimacion_venta",
)

# `app.spapi` y `app.estimacion_fees` estan vetados para el resto de
# `app/precio`, pero la corrida los tiene concedidos arriba de forma
# explicita (precio_write para aplicar, fees para cotizar): se excluyen
# del veto para que la concesion no sea letra muerta. El resto (`httpx`,
# `app.db`, `app.ads`, `time`, `os`, `importlib`, ...) sigue vetado, y lo
# no concedido (p. ej. `app.spapi.client`, el resto de `app.spapi.*`) lo
# frena la lista de permitidos.
_PROHIBIDOS_IMPORTS_CORRIDA = tuple(
    e for e in PROHIBIDOS_PRECIO if e not in ("psycopg", "app.spapi", "app.estimacion_fees")
)

# Un solo dueno por tabla: `corrida.py` abre y cierra su fila de
# `precio_corrida` (S.1), retiene (`precio_retencion`, S.2) y mide la
# compuerta (`precio_compuerta_medicion`, S.3); `ads_optimizer_lock` vive en
# `app/lock.py`; `precio_cambio` en `cambios.py` y la liberacion en `liberaciones.py`.
_ESCRIBE_CORRIDA = (
    "precio_decision",
    "precio_cotizacion",
    "precio_corrida",
    "precio_retencion",
    "precio_compuerta_medicion",
)

# REPRICING 02 S.5: `cambios.py` es el unico escritor de `precio_cambio`
# (el claim `precio:<platform>` en `ads_optimizer_lock` lo delega a `app/lock.py`).
_ESCRIBE_CAMBIOS = ("precio_cambio",)

_ESCRIBE_LOCK = ("ads_optimizer_lock",)

_ESCRIBE_LIBERACION = ("precio_compuerta_liberacion",)

_PATRON_TABLA_ESCRITA = re.compile(
    # El `(?!SET\b)` excluye el `DO UPDATE SET` del claim (ahi no hay
    # tabla entre UPDATE y SET; en un UPDATE real si: `UPDATE t SET`).
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?!SET\b)([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def _import_prohibido_corrida(nombre: str) -> bool:
    return any(
        nombre == entrada or nombre.startswith(f"{entrada}.")
        for entrada in _PROHIBIDOS_IMPORTS_CORRIDA
        if not entrada.startswith("<")
    )


def _fugas_imports_corrida(path: Path, *, permitidos: tuple) -> list[str]:
    import sys as _sys

    def _permitido(nombre: str) -> bool:
        # K7: borde de punto (`app.spapi.precio_write_extra` no pasa por
        # `app.spapi.precio_write`), como en `_import_prohibido_corrida`.
        return nombre.split(".")[0] in _sys.stdlib_module_names or any(
            nombre == p or nombre.startswith(p.rstrip(".") + ".") for p in permitidos
        )

    arbol = ast.parse(path.read_text(encoding="utf-8"))
    fugas: list[str] = []

    def _visitar(nodos: list) -> None:
        for nodo in nodos:
            if _es_bloque_type_checking(nodo):
                continue
            if isinstance(nodo, ast.Import):
                for alias in nodo.names:
                    if _import_prohibido_corrida(alias.name) or not _permitido(alias.name):
                        fugas.append(alias.name)
            elif isinstance(nodo, ast.ImportFrom):
                if nodo.level:
                    fugas.append(f"<relativo-nivel-{nodo.level}>")
                elif nodo.module:
                    candidatos = [nodo.module] + [f"{nodo.module}.{a.name}" for a in nodo.names]
                    for candidato in candidatos:
                        if _import_prohibido_corrida(candidato) or not _permitido(candidato):
                            fugas.append(candidato)
            else:
                _visitar(list(ast.iter_child_nodes(nodo)))

    _visitar(arbol.body)
    return sorted(set(fugas))


def _tablas_escritas(path: Path) -> list[str]:
    return sorted(
        {
            m.group(1)
            for texto in _textos_constantes_fuentes(path)
            for m in _PATRON_TABLA_ESCRITA.finditer(texto)
        }
    )


def test_corrida_solo_importa_permitido():
    """A.5 + Ola E: `corrida.py`, `decision_io.py`, `compuerta_io.py` y
    `reversas.py` no traen red, reloj, entorno, `app.apply` ni nada fuera de
    la lista (el detector muerde: ver fugas sembradas)."""
    for nombre in ("corrida.py", "decision_io.py", "compuerta_io.py", "reversas.py"):
        assert _fugas_imports_corrida(PRECIO / nombre, permitidos=_PERMITIDOS_CORRIDA) == [], nombre


def test_corrida_borde_de_punto_en_permitidos(tmp_path):
    """K7: `app.spapi.precio_write_extra` no pasa por `app.spapi.precio_write` (borde de punto)."""
    sonda = tmp_path / "corrida.py"
    sonda.write_text("import app.spapi.precio_write_extra\n", encoding="utf-8")
    assert "app.spapi.precio_write_extra" in _fugas_imports_corrida(
        sonda, permitidos=_PERMITIDOS_CORRIDA
    )


def test_corrida_sin_reloj_ni_dinamico():
    """A.5 + Ola E: la excepcion no ampara reloj ni import dinamico en la familia corrida."""
    for nombre in ("corrida.py", "decision_io.py", "compuerta_io.py", "reversas.py"):
        arbol = ast.parse((PRECIO / nombre).read_text(encoding="utf-8"))
        assert _usos_reloj(arbol) == [], nombre
        assert _usos_import_dinamico(arbol) == [], nombre


def test_corrida_solo_escribe_sus_tablas():
    """A.5 + REPRICING 02 0.b + S.1 + S.2 + S.3 + Ola E: un solo dueno por
    tabla: `corrida.py` escribe `precio_corrida` y `precio_retencion`,
    `decision_io.py` escribe `precio_decision` y `precio_cotizacion`, y
    `compuerta_io.py` escribe `precio_compuerta_medicion`."""
    assert _tablas_escritas(PRECIO / "corrida.py") == ["precio_corrida", "precio_retencion"]
    assert _tablas_escritas(PRECIO / "decision_io.py") == [
        "precio_cotizacion",
        "precio_decision",
    ]
    assert _tablas_escritas(PRECIO / "compuerta_io.py") == ["precio_compuerta_medicion"]
    union = sorted(
        set(_tablas_escritas(PRECIO / "corrida.py"))
        | set(_tablas_escritas(PRECIO / "decision_io.py"))
        | set(_tablas_escritas(PRECIO / "compuerta_io.py"))
    )
    assert union == sorted(_ESCRIBE_CORRIDA)


def test_cambios_solo_escribe_cambio_y_claim():
    """REPRICING 02 0.b + S.5 + Ola E: `cambios.py` y `reversas.py` escriben
    UNICAMENTE `precio_cambio` (el claim `ads_optimizer_lock` vive en `app/lock.py`)."""
    assert _tablas_escritas(PRECIO / "cambios.py") == sorted(_ESCRIBE_CAMBIOS)
    assert _tablas_escritas(PRECIO / "reversas.py") == sorted(_ESCRIBE_CAMBIOS)
    assert _tablas_escritas(APP / "lock.py") == sorted(_ESCRIBE_LOCK)


def test_liberaciones_solo_escribe_liberacion():
    """REPRICING 02 S.3: `liberaciones.py` es el UNICO escritor de
    `precio_compuerta_liberacion` (dos actores, dos tablas: la corrida
    solo la lee)."""
    assert _tablas_escritas(PRECIO / "liberaciones.py") == sorted(_ESCRIBE_LIBERACION)


def _corrida_mas(extra: str, tmp_path: Path) -> Path:
    destino = tmp_path / "corrida.py"
    destino.write_text(
        (PRECIO / "corrida.py").read_text(encoding="utf-8") + "\n" + extra + "\n",
        encoding="utf-8",
    )
    return destino


def test_candado_imports_corrida_caza_app_apply(tmp_path):
    """A.5, fuga sembrada: `import app.apply` en la corrida sale rojo."""
    copia = _corrida_mas("import app.apply  # fuga\n", tmp_path)
    assert _fugas_imports_corrida(copia, permitidos=_PERMITIDOS_CORRIDA) != []


def test_candado_tablas_corrida_caza_tabla_ads(tmp_path):
    """A.5, fuga sembrada: `INSERT INTO ads_optimizer_goal` sale rojo."""
    copia = _corrida_mas(
        'sql = "INSERT INTO ads_optimizer_goal (a) VALUES (1)"  # fuga\n', tmp_path
    )
    assert set(_tablas_escritas(copia)) - set(_ESCRIBE_CORRIDA) != set()


_PERMITIDOS_JEV = frozenset(
    {
        "app/dashboard_salud.py",  # bloque jev de /salud (S.4)
        "app/dashboard_cortes.py",  # senal en /cortes y /gasto-sin-venta (S.5)
        "app/cli.py",  # despacho de jev-senales, con import tardio (S.4)
        "app/fabrica_web.py",  # asesoria visible del plan de fabrica
    }
)


def _es_modulo_jev(rel: str) -> bool:
    return Path(rel).name.startswith("jev_")


def _candidatos_jev(path: Path, raiz: Path) -> set[str]:
    """Modulos jev_* importados por el archivo, en cualquier forma de import
    y a cualquier profundidad (relativos resueltos contra su paquete)."""
    rel = path.relative_to(raiz).as_posix()
    paquete = rel.removesuffix(".py").split("/")[:-1]
    arbol = ast.parse(path.read_text(encoding="utf-8"))
    hallados: set[str] = set()

    def _visitar(nodos: list) -> None:
        for nodo in nodos:
            # TYPE_CHECKING no corre en runtime: la guarda cubre el acoplamiento real.
            if _es_bloque_type_checking(nodo):
                continue
            if isinstance(nodo, ast.Import):
                hallados.update(alias.name for alias in nodo.names)
            elif isinstance(nodo, ast.ImportFrom):
                if nodo.level:
                    base = paquete[: len(paquete) - nodo.level + 1]
                    if nodo.module:
                        base = [*base, *nodo.module.split(".")]
                    hallados.add(".".join(base))
                    hallados.update(".".join([*base, a.name]) for a in nodo.names)
                elif nodo.module:
                    hallados.add(nodo.module)
                    hallados.update(f"{nodo.module}.{a.name}" for a in nodo.names)
            else:
                _visitar(list(ast.iter_child_nodes(nodo)))

    _visitar(arbol.body)
    return {
        h
        for h in hallados
        if h.startswith("app.jev_") or h.startswith("tools.jev_") or h in ("app.jev",)
    }


def _fugas_jev(raiz: Path) -> list[str]:
    fugas: list[str] = []
    for base in ("app", "tools"):
        for path in sorted((raiz / base).rglob("*.py")):
            rel = path.relative_to(raiz).as_posix()
            if rel in _PERMITIDOS_JEV or _es_modulo_jev(rel):
                continue
            for candidato in sorted(_candidatos_jev(path, raiz)):
                fugas.append(f"{rel}: {candidato}")
    return sorted(fugas)


def test_jev_solo_importa_lo_declarado():
    """S.4 Cambio 11: solo Jev, cli, dashboard, fabrica_web y los CLI de
    tools importan modulos jev_* (el detector muerde: ver fuga sembrada)."""
    assert _fugas_jev(RAIZ) == []


def test_candado_imports_jev_caza_fuga_sembrada(tmp_path):
    """S.4 Cambio 11, fuga sembrada: un import de Jev en el motor sale rojo,
    en sus tres formas (absoluto, desde el paquete y relativo)."""
    (tmp_path / "app").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "app" / "motor.py").write_text(
        "from app import jev_ads  # fuga\n", encoding="utf-8"
    )
    (tmp_path / "app" / "otro.py").write_text(
        "from app.jev_asesor import AsesorAds  # fuga\n", encoding="utf-8"
    )
    (tmp_path / "app" / "hermano.py").write_text(
        "from . import jev_vista  # fuga\n", encoding="utf-8"
    )
    assert _fugas_jev(tmp_path) == [
        "app/hermano.py: app.jev_vista",
        "app/motor.py: app.jev_ads",
        "app/otro.py: app.jev_asesor",
        "app/otro.py: app.jev_asesor.AsesorAds",
    ]


# ---------------------------------------------------------------------------
# BIDS 02 M.3: el ciclo vivo jamas importa la historia congelada
# ---------------------------------------------------------------------------


def _importa_eras(path: Path) -> list[str]:
    """Imports de runtime de `path` que tocan app/optimizer/eras (el modulo
    de historia solo lo importa replay.py)."""
    return _violaciones(_imports_runtime(path), ("app.optimizer.eras",))


def test_ciclo_no_importa_eras():
    """M.3: ningun modulo del ciclo vivo importa app.optimizer.eras en runtime
    (ni absoluto ni relativo de nivel >= 2, que desde app alcanza igual)."""
    modulos_ciclo = (
        "cycle.py",
        "cycle_apply.py",
        "cycle_grupos.py",
        "cycle_hoja.py",
        "cycle_notifica.py",
        "cycle_persistencia.py",
        "cycle_recorrido.py",
        "cycle_serializacion.py",
        "cycle_sombra.py",
        "cycle_target.py",
        "cycle_temporada.py",
    )
    for nombre in modulos_ciclo:
        assert _importa_eras(APP / nombre) == [], nombre


def test_cycle_no_reexporta_simbolos_fuera_de_su_api_publica():
    ruta = APP / "cycle.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    usados = {nodo.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Name)}
    publicos = {"SinPerfilAplicar", "pendiente_bid", "MOTIVO_PRODUCTO_SIN_EVIDENCIA"}
    sobrantes: list[str] = []
    for nodo in arbol.body:
        if not isinstance(nodo, ast.ImportFrom):
            continue
        if not nodo.module or not nodo.module.startswith("app.cycle_"):
            continue
        for alias in nodo.names:
            nombre = alias.asname or alias.name
            es_publico = nombre.startswith("MOTIVO_") or nombre in publicos
            if nombre not in usados and not es_publico:
                sobrantes.append(f"{nodo.module}.{nombre}")
    assert not sobrantes, (
        "cycle.py debe importar privados solo cuando los usa; los demas se "
        f"consumen desde su modulo dueno: {sorted(sobrantes)}"
    )


@pytest.mark.parametrize("nombre", ("retiro_anuncios.py", "bloqueo_dueno_efecto.py"))
def test_sin_reexportaciones(nombre):
    """Cada nombre se importa de su modulo dueno, no de paso por otro."""
    arbol = ast.parse((APP / nombre).read_text(encoding="utf-8"))
    usados = {nodo.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Name)}
    sobrantes = [
        f"{nodo.module}.{alias.name}"
        for nodo in arbol.body
        if isinstance(nodo, ast.ImportFrom) and (nodo.module or "").startswith("app")
        for alias in nodo.names
        if (alias.asname or alias.name) not in usados
    ]
    assert not sobrantes, sorted(sobrantes)


def test_candado_eras_caza_import_sembrado(tmp_path):
    """M.3: el detector muerde: un import de eras en cycle sale listado."""
    sembrado = tmp_path / "cycle.py"
    sembrado.write_text(
        "from app.optimizer import eras\nfrom app.optimizer.eras import decide_bid_era_bandas\n",
        encoding="utf-8",
    )
    assert _importa_eras(sembrado) != []
    sano = tmp_path / "sano.py"
    sano.write_text("from app.optimizer import replay\n", encoding="utf-8")
    assert _importa_eras(sano) == []


# ---------------------------------------------------------------------------
# ENVIOS 01: modelo, clasificador y traductores son puros
# ---------------------------------------------------------------------------

PUROS_ENVIOS = ("modelo.py", "estado.py", "amazon.py", "meli.py")
PROHIBIDOS_ENVIOS = (
    "psycopg",
    "httpx",
    "time",
    "app.db",
    "app.spapi.client",
    "app.meli.client",
    "<import-relativo-nivel-2>",
)


def _fugas_envios(raiz: Path) -> dict[str, list[str]]:
    fugas: dict[str, list[str]] = {}
    for nombre in PUROS_ENVIOS:
        path = raiz / nombre
        if not path.exists():
            continue
        hallado = _violaciones(_imports_runtime(path), PROHIBIDOS_ENVIOS)
        hallado += _usos_reloj(ast.parse(path.read_text(encoding="utf-8")))
        if hallado:
            fugas[nombre] = hallado
    return fugas


def test_envios_puros_sin_io_ni_reloj():
    """Los puros de `app/envios/` no hacen IO ni leen el reloj: la hora entra
    como argumento (`juzgado_al`)."""
    envios = APP / "envios"
    assert (envios / "modelo.py").exists() and (envios / "estado.py").exists()
    assert _fugas_envios(envios) == {}


def test_candado_envios_caza_fugas_sembradas(tmp_path):
    (tmp_path / "modelo.py").write_text(
        "from app.meli import client\nfrom datetime import date\nhoy = date.today()\n",
        encoding="utf-8",
    )
    (tmp_path / "amazon.py").write_text("import psycopg\n", encoding="utf-8")
    (tmp_path / "store.py").write_text("import psycopg\n", encoding="utf-8")
    assert _fugas_envios(tmp_path) == {
        "modelo.py": ["app.meli.client", ".today"],
        "amazon.py": ["psycopg"],
    }


# ---------------------------------------------------------------------------
# PROMOCIONES 01 P3: el modelo de dominio es puro (sin IO ni reloj)
# ---------------------------------------------------------------------------

PROHIBIDOS_PROMOS = (
    "psycopg",
    "httpx",
    "time",
    "app.db",
    "app.meli.client",
    "app.spapi.client",
    "<import-relativo-nivel-2>",
)


def _fugas_promos(raiz: Path) -> dict[str, list[str]]:
    path = raiz / "modelo.py"
    if not path.exists():
        return {}
    hallado = _violaciones(_imports_runtime(path), PROHIBIDOS_PROMOS)
    hallado += _usos_reloj(ast.parse(path.read_text(encoding="utf-8")))
    return {"modelo.py": hallado} if hallado else {}


def test_promos_modelo_puro_sin_io_ni_reloj():
    """`app/promos/modelo.py` es PURO: la red, la base y el reloj viven en
    `app.promos.meli`. La moneda se importa de `PLATAFORMAS_MONEDA` (motor de
    precios), nunca se define un mapa nuevo (Regla 2/4)."""
    assert (APP / "promos" / "modelo.py").exists()
    assert _fugas_promos(APP / "promos") == {}


def test_candado_promos_caza_fugas_sembradas(tmp_path):
    """El candado MUERDE: importa IO o lee el reloj, y falla; el modelo sano no."""
    (tmp_path / "modelo.py").write_text(
        "import psycopg\nfrom datetime import datetime\nhoy = datetime.now()\n",
        encoding="utf-8",
    )
    assert _fugas_promos(tmp_path) == {"modelo.py": ["psycopg", ".now"]}
    (tmp_path / "modelo.py").write_text(
        "from app.optimizer.bid import PLATAFORMAS_MONEDA\n",
        encoding="utf-8",
    )
    assert _fugas_promos(tmp_path) == {}


# PROMOCIONES 01 P5: el evaluador tambien es PURO. Ni base, ni red, ni el
# lector (que hace SQL) ni el reloj: `ahora` entra como argumento, igual que en
# el modelo. Importar tipos puros de `app.promos.modelo` si esta permitido.
PROHIBIDOS_PROMOS_EVALUACION = (
    "psycopg",
    "httpx",
    "time",
    "app.db",
    "app.meli.client",
    "app.spapi.client",
    "app.estimacion_reader",
    "app.promos.lectura",
    "<import-relativo-nivel-2>",
)


def _fugas_evaluacion(raiz: Path) -> dict[str, list[str]]:
    path = raiz / "evaluacion.py"
    if not path.exists():
        return {}
    hallado = _violaciones(_imports_runtime(path), PROHIBIDOS_PROMOS_EVALUACION)
    hallado += _usos_reloj(ast.parse(path.read_text(encoding="utf-8")))
    return {"evaluacion.py": hallado} if hallado else {}


def test_promos_evaluacion_puro_sin_io_ni_reloj():
    """`app/promos/evaluacion.py` decide sin IO ni reloj: la hora entra como
    argumento y el SQL vive en `estimacion_reader` (Regla 2)."""
    assert (APP / "promos" / "evaluacion.py").is_file()
    assert _fugas_evaluacion(APP / "promos") == {}


def test_candado_evaluacion_caza_fugas_sembradas(tmp_path):
    """Regla 9 del candado: una fuga sembrada lo hace fallar con su nombre."""
    (tmp_path / "evaluacion.py").write_text(
        "import psycopg\nfrom datetime import datetime\nhoy = datetime.now()\n",
        encoding="utf-8",
    )
    assert _fugas_evaluacion(tmp_path) == {"evaluacion.py": ["psycopg", ".now"]}
    (tmp_path / "evaluacion.py").write_text(
        "from app.promos.modelo import OfertaPromo\n",
        encoding="utf-8",
    )
    assert _fugas_evaluacion(tmp_path) == {}


# ---------------------------------------------------------------------------
# Ola B2: etiquetas hoja pura (cero imports app.*) y sin mutar conn.row_factory
# ---------------------------------------------------------------------------


def _imports_internos_raiz_app(ruta: Path) -> list[str]:
    """Imports hacia `app` / `app.*` o relativos (`level >= 1`) en un archivo de `app/`."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    propios: set[str] = {
        imp for imp in _imports_runtime(ruta) if imp == "app" or imp.startswith("app.")
    }
    for nodo in _nodos_runtime(arbol):
        if isinstance(nodo, ast.ImportFrom) and nodo.level >= 1:
            propios.add("." * nodo.level + (nodo.module or ""))
    return sorted(propios)


def test_etiquetas_es_hoja_pura(tmp_path):
    """app/etiquetas.py es registro de datos puro: no importa ningun modulo app.* ni relativo."""
    propios = _imports_internos_raiz_app(APP / "etiquetas.py")
    assert propios == [], f"app/etiquetas.py debe ser hoja pura sin imports app.*: {propios}"
    # Prueba del propio candado: detecta `from . import X` (level=1).
    trampa = tmp_path / "etiquetas_trampa.py"
    trampa.write_text("from . import optimizer\nfrom .optimizer import bid\n", encoding="utf-8")
    assert _imports_internos_raiz_app(trampa) == [".", ".optimizer"]


def test_sin_mutacion_global_row_factory():
    """Prohibido mutar `conn.row_factory = ...` sobre conexiones psycopg en app/.

    Usa `app.db.cursor_dict(conn)` o `conn.cursor(row_factory=...)` local.
    Unica excepcion admitida: `con.row_factory = sqlite3.Row` sobre SQLite.
    """
    violaciones: list[str] = []
    for ruta in sorted(APP.rglob("*.py")):
        rel = ruta.relative_to(RAIZ).as_posix()
        for idx, linea in enumerate(ruta.read_text(encoding="utf-8").splitlines(), start=1):
            codigo = linea.split("#", 1)[0]
            if re.search(r"\.row_factory\s*=", codigo) and "sqlite3.Row" not in codigo:
                violaciones.append(f"{rel}:{idx}: {codigo.strip()}")
    assert violaciones == [], (
        "Mutacion global de row_factory prohibida (usa cursor_dict o conn.cursor local): "
        f"{violaciones}"
    )


# ---------------------------------------------------------------------------
# MELI FIXES 02, bloque 2.5: los bucles de reintentos y de paginas viven en
# `app/meli/lectura.py`; los lectores solo declaran numeros y regla de parada.
# ---------------------------------------------------------------------------

_LECTORES_MELI = (
    "meli/client.py",
    "meli_ads/fuente.py",
    "promos/meli.py",
    "reputacion.py",
    "envios/meli_ingesta.py",
)


def _bucles_de_lectura(ruta: Path) -> list[str]:
    """`for ... in range(...)` y `while` cuyo tope nombra intentos o paginas."""
    bucles: list[str] = []
    for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
        if isinstance(nodo, (ast.For, ast.AsyncFor, ast.comprehension)):
            control = nodo.iter
            es_range = isinstance(control, ast.Call) and getattr(control.func, "id", "") == "range"
            if not es_range:
                continue
        elif isinstance(nodo, ast.While):
            control = nodo.test
        else:
            continue
        texto = ast.unparse(control)
        if "intento" in texto or "pagina" in texto:
            bucles.append(f"{ruta.name}: {texto}")
    return bucles


def test_lectores_meli_no_repiten_bucles_de_reintento_ni_de_paginas():
    """Ningun lector de MeLi vuelve a escribir su propio bucle."""
    assert [b for rel in _LECTORES_MELI for b in _bucles_de_lectura(APP / rel)] == []


# ---------------------------------------------------------------------------
# MELI FIXES 02, bloque 2.3: `app/promos/libro.py` es el unico escritor de
# `promo_accion` y los modulos de `app/promos/` solo se importan nombres
# publicos entre si.
# ---------------------------------------------------------------------------

_ESCRITURA_PROMO_ACCION = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:public\.)?promo_accion\b", re.IGNORECASE
)


def _imports_privados_entre_promos(raiz: Path) -> list[str]:
    """`from <hermano de app.promos> import _nombre`, absoluto o relativo."""
    fugas: list[str] = []
    for ruta in sorted(raiz.glob("*.py")):
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if not isinstance(nodo, ast.ImportFrom):
                continue
            modulo = nodo.module or ""
            hermano = nodo.level == 1 or (
                nodo.level == 0 and (modulo == "app.promos" or modulo.startswith("app.promos."))
            )
            if hermano:
                fugas += [f"{ruta.name}: {a.name}" for a in nodo.names if a.name.startswith("_")]
    return fugas


def _escritores_de_promo_accion(raiz: Path) -> list[str]:
    return sorted(
        ruta.relative_to(raiz).as_posix()
        for ruta in raiz.rglob("*.py")
        if any(
            isinstance(nodo, ast.Constant)
            and isinstance(nodo.value, str)
            and _ESCRITURA_PROMO_ACCION.search(nodo.value)
            for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        )
    )


def test_promos_no_importa_nombres_privados_entre_modulos():
    assert _imports_privados_entre_promos(APP / "promos") == []


def test_candado_privados_de_promos_caza_fuga_sembrada(tmp_path):
    (tmp_path / "fuga.py").write_text(
        "from app.promos.acciones import _firma, crea_salir\n"
        "from .libro import _SQL_SELLO\n"
        "from app.db import _otro\n",
        encoding="utf-8",
    )
    assert _imports_privados_entre_promos(tmp_path) == ["fuga.py: _firma", "fuga.py: _SQL_SELLO"]


def test_solo_el_libro_escribe_promo_accion():
    assert _escritores_de_promo_accion(APP) == ["promos/libro.py"]


def test_candado_escritores_de_promo_accion_caza_fugas_sembradas(tmp_path):
    (tmp_path / "a.py").write_text('SQL = """\nUPDATE promo_accion\n SET x = 1"""\n', "utf-8")
    (tmp_path / "b.py").write_text('SQL = "insert into public.promo_accion (a)"\n', "utf-8")
    (tmp_path / "c.py").write_text('SQL = f"DELETE FROM promo_accion {1}"\n', "utf-8")
    (tmp_path / "ok.py").write_text('SQL = "SELECT 1 FROM promo_accion"\n', "utf-8")
    assert _escritores_de_promo_accion(tmp_path) == ["a.py", "b.py", "c.py"]


def test_toda_pantalla_que_escribe_protege_el_doble_envio():
    """Quien llama `Orbit.postJson` usa `enviarUnaVez` o trae su propio candado."""
    con_candado_propio = {"dinero.js", "fabrica.js"}
    sin_candado = [
        ruta.name
        for ruta in sorted((APP / "static" / "js").glob("*.js"))
        if ruta.name not in con_candado_propio
        and "Orbit.postJson(" in (texto := ruta.read_text(encoding="utf-8"))
        and "Orbit.enviarUnaVez(" not in texto
    ]
    assert sin_candado == []


def _plataforma_fuera_de_la_tabla(ruta: Path) -> list[str]:
    """Usos de `getattr`, `es_meli` o la constante "meli" que no sean llave de las
    tablas por plataforma: cada uno es una rama fuera de su carril."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    llaves = {
        id(llave)
        for nodo in arbol.body
        if isinstance(nodo, ast.Assign | ast.AnnAssign)
        and isinstance(nodo.value, ast.Dict)
        and {
            destino.id
            for destino in (nodo.targets if isinstance(nodo, ast.Assign) else [nodo.target])
        }
        & {"_TIPO_CARRIL", "_NOMBRE_PLATAFORMA"}
        for llave in nodo.value.keys
    }
    hallazgos = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Call) and getattr(nodo.func, "id", None) == "getattr":
            hallazgos.append((nodo.lineno, "getattr"))
        elif isinstance(nodo, ast.Name) and nodo.id == "es_meli":
            hallazgos.append((nodo.lineno, "es_meli"))
        elif isinstance(nodo, ast.Constant) and nodo.value == "meli" and id(nodo) not in llaves:
            hallazgos.append((nodo.lineno, "meli"))
    return [f"{linea}: {que}" for linea, que in sorted(hallazgos)]


def test_la_ingesta_de_estimacion_elige_carril_en_una_sola_tabla():
    """MELI FIXES 03 2.2: la plataforma se pregunta una vez, en `_TIPO_CARRIL`."""
    from app import estimacion_ingest
    from app.estimacion_universo import plataformas_con_cotizador

    assert _plataforma_fuera_de_la_tabla(APP / "estimacion_ingest.py") == []
    assert set(estimacion_ingest._TIPO_CARRIL) == set(plataformas_con_cotizador())


# ---------------------------------------------------------------------------
# MELI FIXES 03 2.3: la respuesta al escribir una promocion se interpreta en un
# solo modulo hoja.
# ---------------------------------------------------------------------------


def _constructores_de(clase: str, raiz: Path) -> list[str]:
    hallados = []
    for ruta in sorted(raiz.rglob("*.py")):
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if not isinstance(nodo, ast.Call):
                continue
            func = nodo.func
            nombre = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if nombre == clase:
                hallados.append(ruta.relative_to(RAIZ).as_posix())
                break
    return hallados


def test_acuse_de_promocion_se_construye_en_un_solo_modulo():
    assert _constructores_de("AcusePromo", APP) == ["app/promos/acuse.py"]
    assert _constructores_de("AcusePromo", TOOLS) == []


def test_acuse_de_promocion_es_un_modulo_hoja():
    de_la_app = {
        modulo
        for modulo in _imports_runtime(APP / "promos" / "acuse.py")
        if modulo == "app" or modulo.startswith(("app.", "<import-relativo"))
    }
    ajenos = {m for m in de_la_app if m != "app.redaction" and not m.startswith("app.redaction.")}
    assert ajenos == set()
