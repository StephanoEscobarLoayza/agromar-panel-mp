"""Campaña maracuyá: trazabilidad de la fruta al cliente.

Cadena: lotes de fruta -> corrida (hoja de producción) -> producto terminado (lote de PT y sus tambores). Los despachos son
de otra área y no se llevan aquí.
Tiene sus propias tablas (prefijo `my_`), independientes de la campaña de naranja: los números de lote de las dos
campañas no se mezclan y nada de lo de naranja se toca.

 * my_corridas        una corrida = una hoja del Excel de producción. Lleva el resumen de la hoja y el código del lote de
                      producto terminado (MY-AAMMDD-TIPO).
 * my_corrida_lotes   los lotes de fruta que entraron en la corrida, tal como figuran en la hoja.
 * my_tambores        un tambor de producto terminado (código MY-AAMMDD-TIPO-NNN).
 * my_despachos       (en desuso) tabla de una versión anterior; se conserva vacía, nada la lee ni la escribe.

Se monta desde api.py con `app.include_router(crear_router(engine))`, así el login y el resto del middleware valen igual.
Los datos de las hojas se cargan con `importar_maracuya.py`.
"""
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

import maracuya_recepcion as _recep
import maracuya_productos as _productos
import maracuya_tanques as _tanques
from maracuya_dashboard import armar as armar_dashboard, armar_lotes as armar_dashboard_lotes, avisos_corrida, clave_nombre, fmt_kg as _fmt_kg, nombre_de_codigo

_LOCK_DDL = 727002            # serializa la creación de tablas si dos arranques coinciden

_DDL = [
    """CREATE TABLE IF NOT EXISTS my_corridas (
        id              SERIAL PRIMARY KEY,
        hoja            TEXT NOT NULL UNIQUE,
        fecha           DATE NOT NULL,
        tipo_proceso    TEXT NOT NULL,
        variante        TEXT,
        codigo_lote_pt  TEXT NOT NULL UNIQUE,
        mp_kg           NUMERIC(12,2),
        horas_pulpeado  NUMERIC(7,2),
        volumen_litros  NUMERIC(12,2),
        tambores        INTEGER,
        peso_tambor_kg  NUMERIC(8,2),
        pt_kg           NUMERIC(12,2),
        rendimiento     NUMERIC(9,6),
        brix_tk         NUMERIC(7,3),
        densidad        NUMERIC(8,5),
        masa_jugo_kg    NUMERIC(12,2),
        semilla_kg      NUMERIC(12,2),
        cascara_kg      NUMERIC(12,2),
        estado          TEXT NOT NULL DEFAULT 'cerrada',
        posicion        INTEGER,
        creado          TIMESTAMPTZ NOT NULL DEFAULT now(),
        fecha_final     TIMESTAMP,
        fecha_inicio    TIMESTAMP,
        nombre_manual   TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS my_corrida_lotes (
        id                SERIAL PRIMARY KEY,
        corrida_id        INTEGER NOT NULL REFERENCES my_corridas(id) ON DELETE CASCADE,
        orden             INTEGER NOT NULL,
        lote_numero       INTEGER NOT NULL,
        grp               TEXT,
        fecha_ingreso     DATE,
        procedencia       TEXT,
        distrito          TEXT,
        proveedor         TEXT,
        peso_neto_kg      NUMERIC(12,2),
        mallas            INTEGER,
        peso_con_dscto_kg NUMERIC(12,2),
        brix_recepcion    NUMERIC(7,3),
        brix_linea        NUMERIC(7,3),
        pct_dscto         NUMERIC(9,6),
        kg_dscto          NUMERIC(12,2),
        precio            NUMERIC(8,3)
    )""",
    "CREATE INDEX IF NOT EXISTS my_corrida_lotes_lote_idx ON my_corrida_lotes (lote_numero)",
    "CREATE INDEX IF NOT EXISTS my_corrida_lotes_corrida_idx ON my_corrida_lotes (corrida_id)",
    """CREATE TABLE IF NOT EXISTS my_despachos (
        id              SERIAL PRIMARY KEY,
        fecha           DATE NOT NULL,
        cliente         TEXT NOT NULL,
        guia            TEXT,
        observaciones   TEXT,
        creado          TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS my_tambores (
        id              SERIAL PRIMARY KEY,
        corrida_id      INTEGER NOT NULL REFERENCES my_corridas(id) ON DELETE CASCADE,
        numero          INTEGER NOT NULL,
        codigo          TEXT NOT NULL UNIQUE,
        peso_kg         NUMERIC(8,2),
        despacho_id     INTEGER REFERENCES my_despachos(id) ON DELETE SET NULL,
        UNIQUE (corrida_id, numero)
    )""",
    "CREATE INDEX IF NOT EXISTS my_tambores_despacho_idx ON my_tambores (despacho_id)",
    # paradas (tiempos muertos) de una corrida; las que afectaron a varias corridas en paralelo comparten grupo_id
    """CREATE TABLE IF NOT EXISTS my_paradas (
        id                   SERIAL PRIMARY KEY,
        corrida_id           INTEGER NOT NULL REFERENCES my_corridas(id) ON DELETE CASCADE,
        turno                TEXT,
        hora_inicio          TIMESTAMP NOT NULL,
        hora_fin             TIMESTAMP,
        area_proceso         TEXT,
        tipo_parada          TEXT,
        equipo_afectado      TEXT,
        descripcion_falla    TEXT,
        responsable_solucion TEXT,
        solucion_obs         TEXT,
        recomendacion        TEXT,
        grupo_id             INTEGER,
        creado_en            TIMESTAMPTZ NOT NULL DEFAULT now(),
        CHECK (hora_fin IS NULL OR hora_fin >= hora_inicio)
    )""",
    "CREATE INDEX IF NOT EXISTS my_paradas_corrida_idx ON my_paradas (corrida_id)",
    "CREATE INDEX IF NOT EXISTS my_paradas_grupo_idx ON my_paradas (grupo_id) WHERE grupo_id IS NOT NULL",
]

# columnas que se agregaron después de la primera versión (estado: 'abierta' = en curso, 'cerrada'; posicion: lugar que le dio el usuario)
_MIGRACIONES = [
    "ALTER TABLE my_corridas ADD COLUMN IF NOT EXISTS estado TEXT NOT NULL DEFAULT 'cerrada'",
    "ALTER TABLE my_corridas ADD COLUMN IF NOT EXISTS posicion INTEGER",
    "ALTER TABLE my_corridas ADD COLUMN IF NOT EXISTS fecha_final TIMESTAMP",        # hora (de Lima) en que se finalizó la corrida
    "ALTER TABLE my_corridas ADD COLUMN IF NOT EXISTS fecha_inicio TIMESTAMP",       # hora (de Lima) en que empezó la corrida
    "ALTER TABLE my_corridas ADD COLUMN IF NOT EXISTS nombre_manual TEXT",           # nombre escrito a mano; vacío = el que sale de la fecha y el tipo
]

_tablas_listas = False


def asegurar_tablas(engine) -> None:
    """Crea las tablas de maracuyá la primera vez que se necesitan (no hace falta correr ningún script en cada PC)."""
    global _tablas_listas
    if _tablas_listas:
        return
    with engine.begin() as conn:
        # una sola consulta: si las cinco tablas ya existen no se vuelve a crear nada (cada ida y vuelta a la base cuesta)
        est = conn.execute(text(
            "SELECT (to_regclass('public.my_corridas') IS NOT NULL AND to_regclass('public.my_corrida_lotes') IS NOT NULL "
            "AND to_regclass('public.my_despachos') IS NOT NULL AND to_regclass('public.my_tambores') IS NOT NULL "
            "AND to_regclass('public.my_paradas') IS NOT NULL) AS existen, "
            "(SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'my_corridas' "
            "AND column_name IN ('estado', 'posicion', 'fecha_final', 'fecha_inicio', 'nombre_manual')) AS columnas")).first()
        if not est.existen:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            for sentencia in _DDL:
                conn.execute(text(sentencia))
        elif est.columnas < 5:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            for sentencia in _MIGRACIONES:
                conn.execute(text(sentencia))
    _tablas_listas = True


# ---------------------------------------------------------------------------
# códigos y utilidades
# ---------------------------------------------------------------------------
def codigo_lote_pt(fecha: date, tipo: str, repetido: int = 1) -> str:
    """MY-AAMMDD-TIPO (p. ej. MY-260515-JCC). Si ese mismo día hubo otra corrida del mismo tipo, se le agrega -2, -3…"""
    base = f"MY-{fecha:%y%m%d}-{tipo}"
    return base if repetido <= 1 else f"{base}-{repetido}"


def codigo_tambor(codigo_lote: str, numero: int) -> str:
    return f"{codigo_lote}-{numero:03d}"


def _norm(codigo: str) -> str:
    return re.sub(r"\s+", "", codigo or "").upper()


def _f(v):
    return float(v) if v is not None else None


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def rangos(numeros: List[int]) -> List[List[int]]:
    """[1,2,3,5,8,9] -> [[1,3],[5,5],[8,9]]"""
    salida: List[List[int]] = []
    for n in sorted(numeros):
        if salida and n == salida[-1][1] + 1:
            salida[-1][1] = n
        else:
            salida.append([n, n])
    return salida


def texto_rangos(numeros: List[int]) -> str:
    """[1,2,3,5] -> «1 al 3 y 5»"""
    partes = [f"{a}" if a == b else (f"{a} y {b}" if b == a + 1 else f"{a} al {b}") for a, b in rangos(numeros)]
    if not partes:
        return "—"
    return partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " y " + partes[-1]


def _hoy_peru() -> date:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date()


# ---------------------------------------------------------------------------
# lecturas
# ---------------------------------------------------------------------------
# lo que hace falta de los lotes de una corrida para avisar de diferencias, ya sumado (sin traer los lotes)
_AGREGADOS_LOTES = """
    (SELECT COUNT(*) FROM my_corrida_lotes l WHERE l.corrida_id = c.id) AS n_lotes,
    (SELECT SUM(l.peso_con_dscto_kg) FROM my_corrida_lotes l WHERE l.corrida_id = c.id) AS suma_lotes_kg,
    (SELECT SUM(l.peso_neto_kg) FROM my_corrida_lotes l WHERE l.corrida_id = c.id) AS suma_neto_kg,
    (SELECT COUNT(*) FROM my_corrida_lotes l WHERE l.corrida_id = c.id AND COALESCE(l.proveedor, '') = '') AS sin_proveedor,
    (SELECT COUNT(*) FROM my_corrida_lotes l WHERE l.corrida_id = c.id AND COALESCE(l.procedencia, '') = '') AS sin_procedencia,
    (SELECT COUNT(*) FROM my_corrida_lotes l WHERE l.corrida_id = c.id AND l.brix_recepcion IS NULL) AS sin_brix,
    (SELECT COUNT(*) FROM my_corrida_lotes l WHERE l.corrida_id = c.id AND l.peso_neto_kg IS NULL AND l.peso_con_dscto_kg IS NULL) AS sin_kg"""

_CAMPOS_CORRIDA = """c.id, c.hoja, c.fecha, c.tipo_proceso, c.variante, c.codigo_lote_pt, c.mp_kg, c.horas_pulpeado,
    c.volumen_litros, c.tambores, c.peso_tambor_kg, c.pt_kg, c.rendimiento, c.brix_tk, c.densidad, c.masa_jugo_kg,
    c.semilla_kg, c.cascara_kg, c.estado, c.posicion, c.fecha_inicio, c.fecha_final, c.nombre_manual"""


def _corrida_dict(r) -> dict:
    m = dict(r._mapping if hasattr(r, "_mapping") else r)
    for k, v in list(m.items()):
        if isinstance(v, Decimal):
            m[k] = float(v)
        elif isinstance(v, (date, datetime)):
            m[k] = v.isoformat()
    if m.get("codigo_lote_pt"):
        m["nombre"] = nombre_de_codigo(m["codigo_lote_pt"], m.get("hoja"), m.get("nombre_manual"))      # «05-May-JCC»; la hoja de origen sigue en `hoja`
    return m


def _lotes_de(conn, corrida_id: int) -> List[dict]:
    """Los lotes de la corrida, cada uno con las otras corridas donde también figura (una sola consulta)."""
    filas = conn.execute(text("""
        SELECT l.orden, l.lote_numero, l.grp, l.fecha_ingreso, l.procedencia, l.distrito, l.proveedor, l.peso_neto_kg, l.mallas,
               l.peso_con_dscto_kg, l.brix_recepcion, l.brix_linea, l.pct_dscto, l.kg_dscto,
               (SELECT json_agg(json_build_object('corrida_id', c2.id, 'hoja', c2.hoja, 'fecha', c2.fecha, 'codigo_lote_pt', c2.codigo_lote_pt, 'nombre_manual', c2.nombre_manual)
                                ORDER BY c2.fecha, c2.id)
                FROM my_corrida_lotes l2 JOIN my_corridas c2 ON c2.id = l2.corrida_id
                WHERE l2.lote_numero = l.lote_numero AND l2.corrida_id <> l.corrida_id) AS tambien_en
        FROM my_corrida_lotes l WHERE l.corrida_id = :c ORDER BY l.lote_numero
    """), {"c": corrida_id}).fetchall()
    salida = []
    for f in filas:
        d = _corrida_dict(f)
        d["tambien_en"] = [{**t, "nombre": nombre_de_codigo(t["codigo_lote_pt"], t.get("hoja"), t.get("nombre_manual"))} for t in (d.get("tambien_en") or [])]
        salida.append(d)
    return salida


def _promedio_ponderado(lotes: List[dict], campo: str, peso: str = "peso_neto_kg"):
    num = den = 0.0
    for lo in lotes:
        v, w = lo.get(campo), lo.get(peso)
        if v is not None and w:
            num += v * w
            den += w
    return round(num / den, 2) if den else None


def _alertas(c: dict, lotes: List[dict]) -> List[str]:
    """Diferencias que conviene revisar en la hoja de origen. No se corrigen: se muestran tal como vienen."""
    return avisos_corrida({
        **c, "n_lotes": len(lotes),
        "suma_lotes_kg": sum(lo["peso_con_dscto_kg"] for lo in lotes if lo["peso_con_dscto_kg"] is not None),
        **{f"sin_{k}": sum(1 for lo in lotes if lo.get(campo) in (None, "")) for k, campo in
           (("proveedor", "proveedor"), ("procedencia", "procedencia"), ("brix", "brix_recepcion"))},
        "sin_kg": sum(1 for lo in lotes if lo.get("peso_neto_kg") is None and lo.get("peso_con_dscto_kg") is None),
    })


def traza_producto(conn, codigo: str) -> dict:
    """Del lote de producto terminado (o de un tambor) hacia la fruta que lo originó."""
    cod = _norm(codigo)
    c = conn.execute(text(f"""
        SELECT {_CAMPOS_CORRIDA} FROM my_corridas c
        WHERE c.codigo_lote_pt = :c OR c.id = (SELECT t.corrida_id FROM my_tambores t WHERE t.codigo = :c)
    """), {"c": cod}).first()
    if c is None:
        raise HTTPException(status_code=404, detail=f"No hay ningún lote de producto terminado ni tambor con el código «{codigo.strip()}».")
    corrida = _corrida_dict(c)
    lotes = _lotes_de(conn, corrida["id"])
    tambor = None
    if cod != corrida["codigo_lote_pt"]:                  # lo que se buscó fue un tambor suelto
        t = conn.execute(text("SELECT numero, codigo, peso_kg FROM my_tambores WHERE codigo = :c"), {"c": cod}).first()
        if t is not None:
            tambor = {"numero": t.numero, "codigo": t.codigo, "peso_kg": _f(t.peso_kg)}
    return {
        "consulta": cod,
        "tambor": tambor,
        "corrida": corrida,
        "lotes": lotes,
        "resumen_lotes": {
            "n_lotes": len(lotes),
            "n_proveedores": len({clave_nombre(lo["proveedor"]) for lo in lotes if lo["proveedor"]}),
            "kg_neto": sum(lo["peso_neto_kg"] for lo in lotes if lo["peso_neto_kg"] is not None),
            "kg_con_descuento": sum(lo["peso_con_dscto_kg"] for lo in lotes if lo["peso_con_dscto_kg"] is not None),
            "brix_recepcion": _promedio_ponderado(lotes, "brix_recepcion"),
            "brix_linea": _promedio_ponderado(lotes, "brix_linea"),
        },
        "alertas": _alertas(corrida, lotes),
    }


def _suma_o_nada(valores):
    """La suma de los que tienen dato; None si ninguno lo tiene (el lote todavía sin kg no es «0 kg»)."""
    con = [v for v in valores if v is not None]
    return sum(con) if con else None


def traza_fruta(conn, numero: int) -> dict:
    """De un lote de fruta hacia adelante: en qué corridas entró y qué producto terminado salió de cada una."""
    filas = conn.execute(text(f"""
        SELECT {_CAMPOS_CORRIDA}, l.orden, l.grp, l.fecha_ingreso, l.procedencia, l.distrito, l.proveedor, l.peso_neto_kg AS lote_neto,
               l.mallas, l.peso_con_dscto_kg AS lote_con_dscto, l.brix_recepcion, l.brix_linea, l.kg_dscto
        FROM my_corrida_lotes l JOIN my_corridas c ON c.id = l.corrida_id
        WHERE l.lote_numero = :n ORDER BY c.fecha, c.id, l.orden
    """), {"n": numero}).fetchall()
    if not filas:
        raise HTTPException(status_code=404, detail=f"El lote de fruta {numero} no figura en ninguna corrida de maracuyá.")
    corridas = []
    for f in filas:
        d = _corrida_dict(f)
        corridas.append({
            "corrida": {k: d[k] for k in ("id", "hoja", "nombre", "fecha", "tipo_proceso", "variante", "codigo_lote_pt", "mp_kg", "tambores", "pt_kg", "rendimiento",
                                          "horas_pulpeado", "semilla_kg", "cascara_kg")},
            "lote": {k: d[k] for k in ("grp", "fecha_ingreso", "procedencia", "distrito", "proveedor", "lote_neto", "mallas", "lote_con_dscto", "brix_recepcion", "brix_linea", "kg_dscto")},
        })
    import maracuya_reportes                                           # mismas cifras de jugo y tanques que en los PDF
    extras = maracuya_reportes.completar_periodo(conn, {"corridas": [{"id": c["corrida"]["id"]} for c in corridas]})["corridas"]
    for c, x in zip(corridas, extras):
        c.update(productos=x["productos"], jugo=x["jugo"], brix_tanques=x["brix_tanques"])   # productos: concentrado, aromas, saldos…
    primero = corridas[0]["lote"]
    proveedores = sorted({(c["lote"]["proveedor"] or "").strip() for c in corridas if c["lote"]["proveedor"]})
    return {
        "numero": numero,
        "proveedores": proveedores,
        "procedencia": primero["procedencia"],
        "distrito": primero["distrito"],
        "fecha_ingreso": primero["fecha_ingreso"],
        "kg_neto": _suma_o_nada(c["lote"]["lote_neto"] for c in corridas),
        "kg_usados": _suma_o_nada(c["lote"]["lote_con_dscto"] for c in corridas),
        "corridas": corridas,
    }


def _ventana(camp_desde: Optional[str], camp_hasta: Optional[str]):
    """Fechas de la campaña elegida (AAAA-MM-DD, las dos opcionales): solo cuentan las corridas que caen dentro de ellas.
    Sin ninguna, se ven todas las corridas (como antes de que hubiera campañas)."""
    try:
        d = datetime.strptime(camp_desde, "%Y-%m-%d").date() if camp_desde else None
        h = datetime.strptime(camp_hasta, "%Y-%m-%d").date() if camp_hasta else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Las fechas de la campaña no son válidas. Utilice el formato AAAA-MM-DD.")
    if d and h and d > h:
        raise HTTPException(status_code=400, detail="La campaña no puede terminar antes de empezar.")
    return d, h


def _donde(alias: str, ventana) -> tuple:
    """Condición SQL (y sus parámetros) que limita las corridas `alias` a las fechas de la campaña."""
    d, h = ventana
    cond, par = [], {}
    if d:
        cond.append(f"{alias}.fecha >= :camp_d")
        par["camp_d"] = d
    if h:
        cond.append(f"{alias}.fecha <= :camp_h")
        par["camp_h"] = h
    return ("WHERE " + " AND ".join(cond) if cond else ""), par


# Tambores que deberían salir de lo medido en los tanques (fórmula de planta): litros × Brix ÷ Brix del concentrado ÷ kg por tambor.
BRIX_CONCENTRADO = 50
KG_TAMBOR_CONCENTRADO = 250


def tambores_esperados(tipo: Optional[str], litros_brix) -> Optional[float]:
    """Solo para concentrado (JCC). `litros_brix` es la suma de litros × Brix final de los tanques."""
    if tipo != "JCC" or not litros_brix:
        return None
    return round(float(litros_brix) / BRIX_CONCENTRADO / KG_TAMBOR_CONCENTRADO, 1)


def lista_corridas(conn, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None) -> dict:
    """Las corridas (más recientes primero) y el resumen de la campaña, en una sola consulta."""
    w = _ventana(camp_desde, camp_hasta)
    donde_c, par = _donde("c", w)
    donde_x, _ = _donde("x", w)
    filas = conn.execute(text(f"""
        SELECT {_CAMPOS_CORRIDA}, {_AGREGADOS_LOTES},
               (SELECT COUNT(*) FROM my_mediciones_tanque t WHERE t.corrida_id = c.id) AS n_tanques,
               (SELECT SUM(t.litros * t.brix_final) FROM my_mediciones_tanque t WHERE t.corrida_id = c.id) AS litros_brix,
               (SELECT COUNT(*) FROM my_paradas p WHERE p.corrida_id = c.id) AS n_paradas,
               (SELECT COALESCE(SUM(EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60), 0) FROM my_paradas p
                 WHERE p.corrida_id = c.id AND p.hora_fin IS NOT NULL) AS min_parado,
               (SELECT COUNT(DISTINCT l2.lote_numero) FROM my_corrida_lotes l2 JOIN my_corridas x ON x.id = l2.corrida_id {donde_x}) AS lotes_distintos
        FROM my_corridas c {donde_c} ORDER BY c.fecha DESC, c.id DESC
    """), par).fetchall()
    corridas = [_corrida_dict(f) for f in filas]
    lotes_distintos = corridas[0].get("lotes_distintos", 0) if corridas else 0
    productos = _productos.por_corridas(conn, [c["id"] for c in corridas])
    for c in corridas:
        c["productos"] = productos.get(c["id"], [])
        c.pop("lotes_distintos", None)
        c["avisos"] = avisos_corrida(c)
        c["tambores_esperados"] = tambores_esperados(c.get("tipo_proceso"), c.pop("litros_brix", None))
        for k in ("suma_lotes_kg", "suma_neto_kg", "sin_proveedor", "sin_procedencia", "sin_brix"):
            c.pop(k, None)                        # sin_kg se queda: la pantalla lo pregunta al finalizar
    fechas = [c["fecha"] for c in corridas]
    return {
        "resumen": {
            "corridas": len(corridas), "lotes": lotes_distintos,
            "tambores": sum(c["tambores"] or 0 for c in corridas),
            "pt_kg": sum(c["pt_kg"] or 0 for c in corridas), "mp_kg": sum(c["mp_kg"] or 0 for c in corridas),
            "activas": sum(1 for c in corridas if c.get("estado") == "abierta"),
            "desde": min(fechas) if fechas else None, "hasta": max(fechas) if fechas else None,
        },
        "corridas": corridas,
    }


# ---------------------------------------------------------------------------
# Dashboards, lotes de fruta y sincronización
# ---------------------------------------------------------------------------
def _periodo(desde: Optional[str], hasta: Optional[str], primera: Optional[date], ultima: Optional[date], hoy: date):
    """Período pedido (AAAA-MM-DD). Sin fechas = toda la campaña (de la primera a la última corrida registrada)."""
    try:
        d = datetime.strptime(desde, "%Y-%m-%d").date() if desde else (primera or hoy)
        h = datetime.strptime(hasta, "%Y-%m-%d").date() if hasta else (ultima or hoy)
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas no válidas. Utilice el formato AAAA-MM-DD.")
    if d > h:
        raise HTTPException(status_code=400, detail="La fecha «desde» no puede ser posterior a «hasta».")
    if (h - d).days > 1100:
        raise HTTPException(status_code=400, detail="El período es demasiado largo. Elija un rango de hasta tres años.")
    return d, h


def dashboard(conn, desde: Optional[str], hasta: Optional[str], tipo: Optional[str],
              camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None) -> dict:
    """Panel de producción de la campaña maracuyá (ver maracuya_dashboard.py). Dos consultas en total."""
    from maracuya_dashboard import OTRO, TIPOS
    if tipo is not None and tipo not in (*TIPOS, OTRO):
        raise HTTPException(status_code=400, detail="Tipo de proceso no válido.")
    donde_c, par = _donde("c", _ventana(camp_desde, camp_hasta))
    corridas = [_corrida_dict(f) for f in conn.execute(text(f"""
        SELECT {_CAMPOS_CORRIDA}, {_AGREGADOS_LOTES} FROM my_corridas c {donde_c} ORDER BY c.fecha, c.id
    """), par).fetchall()]
    entregas = [_corrida_dict(f) for f in conn.execute(text(f"""
        SELECT l.corrida_id, l.proveedor, l.procedencia, SUM(l.peso_con_dscto_kg) AS kg
        FROM my_corrida_lotes l JOIN my_corridas c ON c.id = l.corrida_id {donde_c}
        GROUP BY l.corrida_id, l.proveedor, l.procedencia
    """), par).fetchall()]
    paradas = [dict(f._mapping) for f in conn.execute(text(f"""
        SELECT p.corrida_id, p.hora_inicio, p.hora_fin, p.area_proceso, p.tipo_parada
        FROM my_paradas p JOIN my_corridas c ON c.id = p.corrida_id {donde_c}
    """), par).fetchall()]
    fechas = [date.fromisoformat(c["fecha"]) for c in corridas]
    primera, ultima = (min(fechas), max(fechas)) if fechas else (None, None)
    hoy = _hoy_peru()
    d, h = _periodo(desde, hasta, primera, ultima, hoy)
    limites = {"primera": primera.isoformat() if primera else None, "ultima": ultima.isoformat() if ultima else None, "hoy": hoy.isoformat()}
    return armar_dashboard(corridas, entregas, d, h, tipo, limites, paradas)


def _recepcion_de_campana(recepcion: list, c_desde: Optional[date], c_hasta: Optional[date], hoy: date) -> list:
    """Lotes de la hoja de recepción que corresponden a la campaña elegida. La hoja conectada es la de la campaña en curso, así que en una
    campaña abierta entran todos sus lotes (aunque la fruta haya llegado unos días antes del primer día de corrida); en una campaña
    ya finalizada solo entran los que llegaron dentro de sus fechas."""
    if c_hasta is None or c_hasta >= hoy:
        return list(recepcion)
    return [r for r in recepcion if r.get("fecha_ingreso") and (c_desde is None or r["fecha_ingreso"] >= c_desde.isoformat()) and r["fecha_ingreso"] <= c_hasta.isoformat()]


def dashboard_lotes(conn, desde: Optional[str], hasta: Optional[str], camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None) -> dict:
    """Pantalla «Lotes recibidos» de Dashboards: la fruta que llegó en el período y su calidad (ver maracuya_dashboard.armar_lotes)."""
    lotes = lista_lotes(conn, camp_desde, camp_hasta)["lotes"]
    hoy = _hoy_peru()
    recepcion_todo = _recep.lotes(conn) if conn.execute(text("SELECT to_regclass('public.my_recepcion') IS NOT NULL")).scalar() else []
    c_desde, c_hasta = _ventana(camp_desde, camp_hasta)
    recepcion = _recepcion_de_campana(recepcion_todo, c_desde, c_hasta, hoy)
    stock_vigente = c_hasta is None or c_hasta >= hoy                 # el stock de hoy solo tiene sentido en una campaña que sigue abierta
    usados = {l["numero"] for l in lotes}
    fechas = [date.fromisoformat((l.get("fecha_ingreso") or (l.get("ultima") or {}).get("fecha"))[:10])
              for l in lotes if l.get("fecha_ingreso") or (l.get("ultima") or {}).get("fecha")]
    fechas += [date.fromisoformat(r["fecha_ingreso"]) for r in recepcion if r["lote_numero"] not in usados]
    primera, ultima = (min(fechas), max(fechas)) if fechas else (None, None)
    d, h = _periodo(desde, hasta, primera, ultima, hoy)
    limites = {"primera": primera.isoformat() if primera else None, "ultima": ultima.isoformat() if ultima else None, "hoy": hoy.isoformat()}
    return armar_dashboard_lotes(lotes, d, h, limites, recepcion, hoy, recepcion_todo if stock_vigente else [])


def lista_lotes(conn, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None, con_hoja: bool = False) -> dict:
    """Los lotes de fruta de la campaña, uno por número (el mismo lote puede figurar en varias hojas). Una sola consulta.
    Con `con_hoja`, se suman los lotes de la hoja de recepción de Google que todavía no están en ninguna corrida (sin corrida, `ultima` es
    None) y a los demás se les agrega su estado en la hoja."""
    ventana = _ventana(camp_desde, camp_hasta)
    donde_c, par = _donde("c", ventana)
    filas = conn.execute(text(f"""
        SELECT l.lote_numero, l.grp, l.fecha_ingreso, l.procedencia, l.distrito, l.proveedor, l.peso_neto_kg, l.peso_con_dscto_kg,
               l.brix_recepcion, l.brix_linea, c.id AS corrida_id, c.fecha, c.hoja, c.codigo_lote_pt, c.tipo_proceso
        FROM my_corrida_lotes l JOIN my_corridas c ON c.id = l.corrida_id {donde_c}
        ORDER BY c.fecha, c.id, l.orden
    """), par).fetchall()
    lotes: dict = {}
    for f in filas:
        d = _corrida_dict(f)
        x = lotes.setdefault(d["lote_numero"], {
            "numero": d["lote_numero"], "grp": None, "fecha_ingreso": None, "procedencia": None, "distrito": None, "proveedor": None,
            "neto_kg": 0.0, "con_dscto_kg": 0.0, "_bn": 0.0, "_bl": 0.0, "_pn": 0.0, "_pl": 0.0, "corridas": 0,
            "ultima": None, "tipos": [],
        })
        for k in ("grp", "fecha_ingreso", "procedencia", "distrito", "proveedor"):
            if not x[k] and d.get(k):
                x[k] = d[k]
        x["neto_kg"] += d["peso_neto_kg"] or 0.0
        x["con_dscto_kg"] += d["peso_con_dscto_kg"] or 0.0
        if d["brix_recepcion"] is not None and d["peso_neto_kg"]:
            x["_bn"] += d["brix_recepcion"] * d["peso_neto_kg"]
            x["_pn"] += d["peso_neto_kg"]
        if d["brix_linea"] is not None and d["peso_neto_kg"]:
            x["_bl"] += d["brix_linea"] * d["peso_neto_kg"]
            x["_pl"] += d["peso_neto_kg"]
        x["corridas"] += 1
        if d["tipo_proceso"] not in x["tipos"]:
            x["tipos"].append(d["tipo_proceso"])
        x["ultima"] = {"fecha": d["fecha"], "hoja": d["hoja"], "nombre": d["nombre"], "codigo": d["codigo_lote_pt"], "tipo": d["tipo_proceso"]}
    salida = []
    for x in lotes.values():
        bn, bl, pn, pl = x.pop("_bn"), x.pop("_bl"), x.pop("_pn"), x.pop("_pl")
        x["brix_recepcion"] = round(bn / pn, 2) if pn else None
        x["brix_linea"] = round(bl / pl, 2) if pl else None
        x["neto_kg"], x["con_dscto_kg"] = round(x["neto_kg"], 3), round(x["con_dscto_kg"], 3)
        salida.append(x)
    if con_hoja and conn.execute(text("SELECT to_regclass('public.my_recepcion') IS NOT NULL")).scalar():
        hoja = _recep.lotes(conn)
        por_numero = {r["lote_numero"]: r for r in hoja}
        for x in salida:
            r = por_numero.get(x["numero"])
            x.update({"estado": r["estado"], "ubicacion": r["ubicacion"], "saldo_kg": r["saldo_kg"]} if r else {"estado": None, "ubicacion": None, "saldo_kg": None})
        ya = {x["numero"] for x in salida}
        for r in _recepcion_de_campana(hoja, ventana[0], ventana[1], _hoy_peru()):
            if r["lote_numero"] in ya:
                continue
            salida.append({
                "numero": r["lote_numero"], "grp": None, "fecha_ingreso": r["fecha_ingreso"], "procedencia": r["procedencia"], "distrito": None,
                "proveedor": r["proveedor"], "neto_kg": r["peso_neto_kg"] or 0.0, "con_dscto_kg": 0.0, "corridas": 0, "ultima": None, "tipos": [],
                "brix_recepcion": r["brix_recepcion"], "brix_linea": None, "estado": r["estado"], "ubicacion": r["ubicacion"],
                "saldo_kg": r["saldo_kg"], "desde_hoja": True,
            })
    salida.sort(key=lambda x: ((x["ultima"] or {}).get("fecha") or x["fecha_ingreso"] or "", x["numero"]), reverse=True)
    return {
        "lotes": salida,
        "resumen": {
            "lotes": len(salida), "neto_kg": round(sum(x["neto_kg"] for x in salida), 3),
            "proveedores": len({clave_nombre(x["proveedor"]) for x in salida if x["proveedor"]}),
            "repetidos": sum(1 for x in salida if x["corridas"] > 1),
        },
    }


def estado_sync(conn) -> dict:
    """De dónde vienen hoy los datos y qué se cargó: conteos y las últimas hojas cargadas."""
    r = conn.execute(text("""
        SELECT (SELECT COUNT(*) FROM my_corridas) AS corridas, (SELECT COUNT(*) FROM my_corrida_lotes) AS filas_lotes,
               (SELECT COUNT(DISTINCT lote_numero) FROM my_corrida_lotes) AS lotes, (SELECT COUNT(*) FROM my_tambores) AS tambores,
               (SELECT MAX(creado) FROM my_corridas) AS ultima_carga, (SELECT MIN(fecha) FROM my_corridas) AS desde,
               (SELECT MAX(fecha) FROM my_corridas) AS hasta
    """)).first()
    recientes = conn.execute(text("""
        SELECT hoja, fecha, tipo_proceso, codigo_lote_pt, creado FROM my_corridas ORDER BY creado DESC, id DESC LIMIT 8
    """)).fetchall()
    d = _corrida_dict(r)
    d["recientes"] = [_corrida_dict(x) for x in recientes]
    return d


MAX_EXCEL_BYTES = 40 * 1024 * 1024


def sincronizar_excel(engine, contenido: bytes, actualizar: bool, simular: bool) -> dict:
    """Carga (o simula la carga de) las hojas de un Excel de producción. Todo o nada: si algo falla no queda nada a medias."""
    import importar_maracuya as imp
    try:
        corridas, avisos_lectura = imp.leer_libro(BytesIO(contenido))
    except Exception:
        raise HTTPException(status_code=400, detail="No se pudo leer el archivo. Suba el Excel de producción de maracuyá (.xlsx), sin contraseña.")
    if not corridas:
        raise HTTPException(status_code=400, detail="El archivo no tiene ninguna hoja de corrida de maracuyá. Las hojas deben llamarse, por ejemplo, «15-mayo-jcc my».")
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            antes = {r.hoja for r in conn.execute(text("SELECT hoja FROM my_corridas"))}
            nuevas, actualizadas, saltadas, avisos_carga = imp.cargar(conn, corridas, actualizar)
            if simular:
                tx.rollback()
            else:
                tx.commit()
        except Exception:
            tx.rollback()
            raise
    return {
        "simulado": simular, "hojas_en_el_archivo": len(corridas), "nuevas": nuevas, "actualizadas": actualizadas, "saltadas": saltadas,
        "hojas_nuevas": [c["hoja"] for c in corridas if c["hoja"] not in antes],
        "avisos": [*avisos_lectura, *avisos_carga],
    }


# ---------------------------------------------------------------------------
# router
# ---------------------------------------------------------------------------
def _archivo(contenido: bytes, nombre: str, media_type: str, inline: bool = False) -> Response:
    """Respuesta de un PDF o un Excel. Sin caché: el mismo enlace siempre debe traer los datos de ahora."""
    nombre = re.sub(r'[\\/:*?"<>|\s]+', "-", nombre)
    return Response(content=contenido, media_type=media_type,
                    headers={"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{nombre}"', "Cache-Control": "no-store"})


def crear_router(engine) -> APIRouter:
    router = APIRouter()

    @router.get("/api/maracuya/corridas")
    def corridas(camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
        """Las corridas de la campaña y su resumen (corridas, lotes, tambores, kg). Con `camp_desde`/`camp_hasta`, solo las de esa campaña."""
        asegurar_tablas(engine)
        _tanques.asegurar_tablas(engine)
        with engine.connect() as conn:
            return lista_corridas(conn, camp_desde, camp_hasta)

    @router.get("/api/maracuya/dashboard")
    def panel(desde: Optional[str] = None, hasta: Optional[str] = None, tipo: Optional[str] = None,
              camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
        """Dashboards de producción ya agregado (totales, series y comparación con el período anterior)."""
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return dashboard(conn, desde, hasta, tipo, camp_desde, camp_hasta)

    @router.get("/api/maracuya/dashboard/lotes")
    def panel_lotes(desde: Optional[str] = None, hasta: Optional[str] = None,
                    camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
        """Dashboards, pantalla «Lotes recibidos»: fruta recibida en el período y su calidad."""
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return dashboard_lotes(conn, desde, hasta, camp_desde, camp_hasta)

    @router.get("/api/maracuya/lotes")
    def lotes(camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
        asegurar_tablas(engine)
        _recep.asegurar_tablas(engine)
        with engine.connect() as conn:
            return lista_lotes(conn, camp_desde, camp_hasta, con_hoja=True)

    @router.get("/api/maracuya/sync/estado")
    def sync_estado():
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return estado_sync(conn)

    @router.post("/api/maracuya/sync/excel")
    async def sync_excel(request: Request, actualizar: bool = False, simular: bool = True):
        """Recibe el Excel de producción (el cuerpo es el archivo tal cual). Por omisión solo simula: no guarda nada."""
        asegurar_tablas(engine)
        contenido = await request.body()
        if not contenido:
            raise HTTPException(status_code=400, detail="No llegó ningún archivo.")
        if len(contenido) > MAX_EXCEL_BYTES:
            raise HTTPException(status_code=413, detail="El archivo es demasiado grande (máximo 40 MB).")
        return await run_in_threadpool(sincronizar_excel, engine, contenido, actualizar, simular)

    @router.get("/api/maracuya/producto/{codigo}")
    def producto(codigo: str):
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return traza_producto(conn, codigo)

    @router.get("/api/maracuya/fruta/{numero}")
    def fruta(numero: int):
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return traza_fruta(conn, numero)

    # ---- registro de corridas y de sus lotes (ver maracuya_registro.py)
    import maracuya_registro as reg

    @router.get("/api/maracuya/corridas/{corrida_id}")
    def corrida_detalle(corrida_id: int):
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return reg.detalle_corrida(conn, corrida_id)

    @router.post("/api/maracuya/corridas")
    def corrida_nueva(p: reg.CorridaNueva):
        asegurar_tablas(engine)
        return reg.crear_corrida(engine, p)

    @router.post("/api/maracuya/corridas/orden")        # antes que la ruta con {corrida_id}, si no «orden» se tomaría por un número
    def corridas_orden(p: reg.OrdenCorridas):
        asegurar_tablas(engine)
        return reg.guardar_orden(engine, p.ids)

    @router.post("/api/maracuya/corridas/{corrida_id}")
    def corrida_cambiar(corrida_id: int, p: reg.CorridaCampos):
        asegurar_tablas(engine)
        return reg.actualizar_corrida(engine, corrida_id, p)

    @router.delete("/api/maracuya/corridas/{corrida_id}")
    def corrida_borrar(corrida_id: int):
        asegurar_tablas(engine)
        return reg.borrar_corrida(engine, corrida_id)

    @router.post("/api/maracuya/corridas/{corrida_id}/datos")
    def corrida_datos(corrida_id: int, p: reg.DatosCorrida):
        asegurar_tablas(engine)
        return reg.cambiar_datos(engine, corrida_id, p)

    @router.post("/api/maracuya/corridas/{corrida_id}/finalizar")
    def corrida_finalizar(corrida_id: int, p: Optional[reg.Finalizacion] = None):
        asegurar_tablas(engine)
        return reg.cambiar_estado(engine, corrida_id, "cerrada", p.fecha_final if p else None)

    @router.post("/api/maracuya/corridas/{corrida_id}/reabrir")
    def corrida_reabrir(corrida_id: int):
        asegurar_tablas(engine)
        return reg.cambiar_estado(engine, corrida_id, "abierta")

    # ---- reportes (ver maracuya_reportes.py)
    import maracuya_reportes as rep

    @router.get("/api/maracuya/corridas/{corrida_id}/reporte.pdf")
    def corrida_reporte(corrida_id: int):
        """PDF de cuadre de una corrida."""
        asegurar_tablas(engine)
        import maracuya_paradas as par_, maracuya_tanques as tq_
        tq_.asegurar_tablas(engine)
        with engine.connect() as conn:
            d = reg.detalle_corrida(conn, corrida_id)
            paradas = par_.listar(conn, corrida_id)
            tanques = tq_.listar(conn, corrida_id)
            productos = _productos.listar(conn, corrida_id)
        pdf = rep.generar_reporte_corrida_pdf(d["corrida"], d["lotes"], d["alertas"], paradas, tanques, productos)
        return _archivo(pdf, f"cuadre-maracuya-{d['corrida']['nombre']}.pdf", "application/pdf", inline=True)

    @router.get("/api/maracuya/corridas/{corrida_id}/trazabilidad.xlsx")
    def corrida_trazabilidad(corrida_id: int):
        """Excel de trazabilidad de una corrida: sus lotes de fruta, su resumen y sus tambores."""
        asegurar_tablas(engine)
        with engine.connect() as conn:
            d = reg.detalle_corrida(conn, corrida_id)
            tambores = [_corrida_dict(t) for t in conn.execute(text(
                "SELECT numero, codigo, peso_kg FROM my_tambores WHERE corrida_id = :i ORDER BY numero"), {"i": corrida_id})]
            import maracuya_paradas as par_, maracuya_tanques as tq_
            tq_.asegurar_tablas(engine)
            paradas, tanques = par_.listar(conn, corrida_id), tq_.listar(conn, corrida_id)
            productos = _productos.listar(conn, corrida_id)
        xlsx = rep.generar_trazabilidad_xlsx(d["corrida"], d["lotes"], tambores, tanques, paradas, productos)
        return _archivo(xlsx, f"trazabilidad-maracuya-{d['corrida']['nombre']}.xlsx",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @router.get("/api/maracuya/reporte-periodo.pdf")
    def reporte_periodo(desde: str, hasta: str, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
        """Resumen de producción de un rango de fechas (lo mismo que muestra Dashboards para ese período)."""
        asegurar_tablas(engine)
        import maracuya_tanques as tq_
        tq_.asegurar_tablas(engine)
        with engine.connect() as conn:
            datos = rep.completar_periodo(conn, dashboard(conn, desde, hasta, None, camp_desde, camp_hasta))
        return _archivo(rep.generar_reporte_periodo_pdf(datos), f"resumen-maracuya-{desde}-a-{hasta}.pdf", "application/pdf", inline=True)

    @router.post("/api/maracuya/corridas/{corrida_id}/lotes")
    def corrida_lote_nuevo(corrida_id: int, p: reg.LoteEntrada):
        asegurar_tablas(engine)
        return reg.agregar_lote(engine, corrida_id, p)

    @router.post("/api/maracuya/corridas/{corrida_id}/lotes/{fila_id}")
    def corrida_lote_cambiar(corrida_id: int, fila_id: int, p: reg.LoteEntrada):
        asegurar_tablas(engine)
        return reg.cambiar_lote(engine, corrida_id, fila_id, p)

    @router.post("/api/maracuya/corridas/{corrida_id}/descuentos")
    def corrida_descuentos(corrida_id: int, p: reg.Descuentos):
        """Los descuentos (%) de los lotes de la corrida, todos juntos."""
        asegurar_tablas(engine)
        return reg.guardar_descuentos(engine, corrida_id, p)

    @router.delete("/api/maracuya/corridas/{corrida_id}/lotes/{fila_id}")
    def corrida_lote_quitar(corrida_id: int, fila_id: int):
        asegurar_tablas(engine)
        return reg.quitar_lote(engine, corrida_id, fila_id)

    @router.get("/api/maracuya/lotes/{numero}/ficha")
    def lote_ficha(numero: int):
        asegurar_tablas(engine)
        _recep.asegurar_tablas(engine)
        with engine.connect() as conn:
            return reg.ficha_lote(conn, numero)

    # ---- hoja de recepción de Google (lotes de fruta; ver maracuya_recepcion.py)
    class EnlaceRecepcion(BaseModel):
        enlace: str

    @router.get("/api/maracuya/recepcion")
    def recepcion_estado():
        _recep.asegurar_tablas(engine)
        with engine.connect() as conn:
            return _recep.estado(conn)

    @router.post("/api/maracuya/recepcion/enlace")
    async def recepcion_enlace(p: EnlaceRecepcion):
        """Guarda el enlace de la hoja y la lee de una vez."""
        _recep.asegurar_tablas(engine)
        return await run_in_threadpool(_recep.guardar_enlace, engine, p.enlace)

    @router.post("/api/maracuya/recepcion/sync")
    async def recepcion_sync():
        return await run_in_threadpool(_recep.sincronizar, engine)

    @router.delete("/api/maracuya/recepcion/enlace")
    def recepcion_quitar():
        _recep.asegurar_tablas(engine)
        _recep.quitar_enlace(engine)
        return {"ok": True}

    # ---- paradas (tiempos muertos de una corrida; ver maracuya_paradas.py)
    import maracuya_paradas as par

    @router.get("/api/maracuya/corridas/{corrida_id}/paradas")
    def paradas_de_corrida(corrida_id: int):
        asegurar_tablas(engine)
        with engine.connect() as conn:
            return par.listar(conn, corrida_id)

    @router.get("/api/maracuya/paradas/export.xlsx")      # antes que las rutas con {parada_id}
    def paradas_excel(desde: str, hasta: str):
        """Excel de las paradas registradas entre dos fechas (`hasta` cuenta el día completo): el mismo libro que el de naranja."""
        try:
            d_desde, d_hasta = datetime.strptime(desde, "%Y-%m-%d").date(), datetime.strptime(hasta, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Fechas no válidas. Utilice el formato AAAA-MM-DD.")
        if d_desde > d_hasta:
            raise HTTPException(status_code=400, detail="La fecha 'desde' no puede ser posterior a 'hasta'.")
        asegurar_tablas(engine)
        from reporte_paradas import generar_paradas_periodo_xlsx
        with engine.connect() as conn:
            filas = par.filas_para_excel(conn, d_desde, d_hasta)
        return _archivo(generar_paradas_periodo_xlsx(d_desde, d_hasta, filas, turnos=par.TURNOS), f"paradas-maracuya-{d_desde:%Y%m%d}-a-{d_hasta:%Y%m%d}.xlsx",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @router.post("/api/maracuya/paradas")
    def parada_nueva(p: par.NuevaParada):
        asegurar_tablas(engine)
        return par.crear(engine, p)

    @router.post("/api/maracuya/paradas/{parada_id}/cerrar")
    def parada_cerrar(parada_id: int, p: par.CerrarParada):
        asegurar_tablas(engine)
        return par.cerrar(engine, parada_id, p)

    @router.post("/api/maracuya/paradas/{parada_id}")
    def parada_cambiar(parada_id: int, p: par.DatosParada):
        asegurar_tablas(engine)
        return par.editar(engine, parada_id, p)

    @router.delete("/api/maracuya/paradas/{parada_id}")
    def parada_quitar(parada_id: int):
        asegurar_tablas(engine)
        return par.eliminar(engine, parada_id)

    # ---- productos de una corrida, como en naranja (ver maracuya_productos.py)
    @router.get("/api/maracuya/corridas/{corrida_id}/productos")
    def productos_de_corrida(corrida_id: int):
        with engine.connect() as conn:
            return _productos.listar(conn, corrida_id)

    @router.post("/api/maracuya/corridas/{corrida_id}/productos")
    def producto_nuevo(corrida_id: int, p: _productos.DatosProducto):
        asegurar_tablas(engine)
        _productos.asegurar_tablas(engine)
        return _productos.crear(engine, corrida_id, p)

    @router.post("/api/maracuya/corridas/{corrida_id}/productos/{producto_id}")
    def producto_editar(corrida_id: int, producto_id: int, p: _productos.DatosProducto):
        _productos.asegurar_tablas(engine)
        return _productos.editar(engine, corrida_id, producto_id, p)

    @router.delete("/api/maracuya/corridas/{corrida_id}/productos/{producto_id}")
    def producto_borrar(corrida_id: int, producto_id: int):
        _productos.asegurar_tablas(engine)
        return _productos.borrar(engine, corrida_id, producto_id)

    # ---- medición de tanques (ver maracuya_tanques.py)
    import maracuya_tanques as tq

    @router.get("/api/maracuya/corridas/{corrida_id}/mediciones-tanque")
    def tanques_de_corrida(corrida_id: int):
        asegurar_tablas(engine)
        tq.asegurar_tablas(engine)
        with engine.connect() as conn:
            return tq.listar(conn, corrida_id)

    @router.post("/api/maracuya/mediciones-tanque")
    def tanque_nuevo(p: tq.NuevoTanque):
        asegurar_tablas(engine)
        tq.asegurar_tablas(engine)
        return tq.crear(engine, p)

    @router.post("/api/maracuya/mediciones-tanque/{medicion_id}")
    def tanque_cambiar(medicion_id: int, p: tq.DatosTanque):
        asegurar_tablas(engine)
        tq.asegurar_tablas(engine)
        return tq.editar(engine, medicion_id, p)

    @router.delete("/api/maracuya/mediciones-tanque/{medicion_id}")
    def tanque_quitar(medicion_id: int):
        asegurar_tablas(engine)
        tq.asegurar_tablas(engine)
        return tq.eliminar(engine, medicion_id)

    return router
