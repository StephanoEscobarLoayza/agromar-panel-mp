"""Campaña maracuyá: registro de corridas y de los lotes de fruta que entran en ellas.

Es la parte de escritura de la sección (crear una corrida, registrar o corregir sus lotes, borrarla). Una corrida creada aquí es
igual a la que llega de una hoja del Excel: mismas tablas (`my_corridas`, `my_corrida_lotes`, `my_tambores`), misma forma de
nombrarla («15-mayo-jcc my») y mismo código de lote de producto terminado (MY-AAMMDD-TIPO). Así el resto de la sección
(Dashboards, Lotes, Trazabilidad) la ve sin ningún cambio.

Reglas que se cuidan:
  * Los datos se validan en el servidor (rangos razonables, un lote no se repite dentro de la corrida).
  * Si una corrida tiene su materia prima igual a la suma de sus lotes, esa suma se mantiene al agregar, corregir o quitar lotes.
    Si la hoja traía otra cifra distinta a propósito (queda como aviso en la corrida), no se toca.
  * El rendimiento siempre sale de producto terminado ÷ materia prima.
  * Los tambores de la corrida (del 1 al N) se ajustan al número indicado.
Nada de esto toca las tablas de naranja.
"""
import re
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import text

import maracuya

TIPOS = ("JSA", "JCC", "JSC")
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
MAX_LOTES = 80                     # los mismos que lee el importador de hojas


# ---------------------------------------------------------------------------
# entradas
# ---------------------------------------------------------------------------
class LoteEntrada(BaseModel):
    lote_numero: int
    grp: Optional[str] = None
    fecha_ingreso: Optional[str] = None
    procedencia: Optional[str] = None
    distrito: Optional[str] = None
    proveedor: Optional[str] = None
    peso_neto_kg: Optional[float] = None      # None = el lote todavía está ingresando: los kg se anotan después
    mallas: Optional[int] = None
    kg_dscto: Optional[float] = None
    peso_con_dscto_kg: Optional[float] = None
    brix_recepcion: Optional[float] = None
    brix_linea: Optional[float] = None
    precio: Optional[float] = None


class CorridaCampos(BaseModel):
    """Lo que se puede indicar de una corrida (todo opcional salvo en la alta: fecha y tipo)."""
    mp_kg: Optional[float] = None
    horas_pulpeado: Optional[float] = None
    volumen_litros: Optional[float] = None
    tambores: Optional[int] = None
    peso_tambor_kg: Optional[float] = None
    pt_kg: Optional[float] = None
    brix_tk: Optional[float] = None
    densidad: Optional[float] = None
    semilla_kg: Optional[float] = None
    cascara_kg: Optional[float] = None


class CorridaNueva(CorridaCampos):
    fecha: str
    tipo_proceso: str
    variante: Optional[str] = None            # «ORG NP» (orgánica / no pasteurizada) o vacío
    hoja: Optional[str] = None                # nombre de la corrida; vacío = se genera («15-mayo-jcc my»)
    lotes: List[LoteEntrada] = []


# (campo, etiqueta, mínimo, máximo, decimales)
_LIMITES = {
    "mp_kg": ("La materia prima", 0, 500000, 2), "horas_pulpeado": ("Las horas de pulpeado", 0, 100, 2),
    "volumen_litros": ("El volumen", 0, 500000, 2), "peso_tambor_kg": ("El peso del tambor", 0, 2000, 2),
    "pt_kg": ("El producto terminado", 0, 500000, 2), "brix_tk": ("El brix del tanque", 0, 100, 3),
    "densidad": ("La densidad", 0.3, 3, 5), "semilla_kg": ("La semilla", 0, 500000, 2), "cascara_kg": ("La cáscara", 0, 500000, 2),
}


def _hoy() -> date:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date()


def _num(valor, nombre: str, minimo: float, maximo: float, dec: int):
    if valor is None:
        return None
    if valor != valor or valor in (float("inf"), float("-inf")):
        raise HTTPException(status_code=400, detail=f"{nombre} no es un número válido.")
    if valor < minimo or valor > maximo:
        raise HTTPException(status_code=400, detail=f"{nombre} debe estar entre {minimo:g} y {maximo:g}.")
    return round(float(valor), dec)


def _texto(v, largo: int = 120) -> Optional[str]:
    t = re.sub(r"\s+", " ", v or "").strip()
    if len(t) > largo:
        raise HTTPException(status_code=400, detail=f"El texto «{t[:20]}…» es demasiado largo (máximo {largo} letras).")
    return t or None


def _fecha(txt: Optional[str], nombre: str, permitir_futuro: bool = False) -> Optional[date]:
    if not (txt or "").strip():
        return None
    try:
        f = date.fromisoformat(txt.strip()[:10])
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{nombre} no es una fecha válida.")
    if f.year < 2024:
        raise HTTPException(status_code=400, detail=f"{nombre} no es una fecha válida.")
    if not permitir_futuro and f > _hoy() + timedelta(days=1):
        raise HTTPException(status_code=400, detail=f"{nombre} no puede ser futura.")
    return f


def validar_campos(p: CorridaCampos, solo_indicados: bool) -> dict:
    """Los campos de la corrida ya validados. Con `solo_indicados` devuelve únicamente los que vinieron en la petición."""
    indicados = p.model_fields_set
    salida = {}
    for k, (nombre, mn, mx, dec) in _LIMITES.items():
        if solo_indicados and k not in indicados:
            continue
        salida[k] = _num(getattr(p, k), nombre, mn, mx, dec)
    if not solo_indicados or "tambores" in indicados:
        t = p.tambores
        if t is not None and (t < 0 or t > 999):
            raise HTTPException(status_code=400, detail="Los tambores deben estar entre 0 y 999.")
        salida["tambores"] = t
    return salida


def validar_lote(l: LoteEntrada) -> dict:
    if l.lote_numero < 1 or l.lote_numero > 9999999:
        raise HTTPException(status_code=400, detail="El número de lote no es válido.")
    neto = _num(l.peso_neto_kg, f"El peso neto del lote {l.lote_numero}", 0.01, 200000, 2)
    kg_dscto = _num(l.kg_dscto, f"El descuento del lote {l.lote_numero}", 0, 200000, 2)
    if neto is None and (kg_dscto is not None or l.peso_con_dscto_kg is not None):
        raise HTTPException(status_code=400, detail=f"Registre primero el peso neto del lote {l.lote_numero}.")
    if kg_dscto is not None and kg_dscto > neto:
        raise HTTPException(status_code=400, detail=f"El descuento del lote {l.lote_numero} no puede ser mayor que su peso neto.")
    con = _num(l.peso_con_dscto_kg, f"El peso con descuento del lote {l.lote_numero}", 0, 200000, 2)
    if con is None:
        con = None if neto is None else round(neto - (kg_dscto or 0), 2)
    elif kg_dscto is None and neto >= con:
        kg_dscto = round(neto - con, 2)
    if l.mallas is not None and (l.mallas < 0 or l.mallas > 100000):
        raise HTTPException(status_code=400, detail=f"Las mallas del lote {l.lote_numero} no son válidas.")
    return {
        "lote_numero": l.lote_numero, "grp": _texto(l.grp, 20), "fecha_ingreso": _fecha(l.fecha_ingreso, f"La fecha de ingreso del lote {l.lote_numero}"),
        "procedencia": (_texto(l.procedencia) or "").upper() or None, "distrito": (_texto(l.distrito) or "").upper() or None,
        "proveedor": _texto(l.proveedor), "peso_neto_kg": neto, "mallas": l.mallas, "peso_con_dscto_kg": con,
        "brix_recepcion": _num(l.brix_recepcion, f"El brix de recepción del lote {l.lote_numero}", 0, 100, 3),
        "brix_linea": _num(l.brix_linea, f"El brix de línea del lote {l.lote_numero}", 0, 100, 3),
        "pct_dscto": round(kg_dscto / neto, 6) if kg_dscto is not None else None, "kg_dscto": kg_dscto,
        "precio": _num(l.precio, f"El precio del lote {l.lote_numero}", 0, 100000, 3),
    }


# ---------------------------------------------------------------------------
# nombres y códigos
# ---------------------------------------------------------------------------
def nombre_hoja(fecha: date, tipo: str, variante: Optional[str], k: int) -> str:
    """«15-mayo-jcc my»; si ese día ya hay otra del mismo tipo: «15.1-mayo-jcc my», «15.2-…» (como en el Excel)."""
    dia = f"{fecha.day:02d}" if k <= 1 else f"{fecha.day:02d}.{k - 1}"
    return f"{dia}-{MESES[fecha.month - 1]}-{tipo.lower()} my" + (" NP org" if variante else "")


def _sync_tambores(conn, corrida_id: int, codigo: str, n: Optional[int]):
    n = n or 0
    ahora = conn.execute(text("SELECT COALESCE(MAX(numero), 0) FROM my_tambores WHERE corrida_id = :c"), {"c": corrida_id}).scalar_one()
    if n > ahora:
        conn.execute(text("""
            INSERT INTO my_tambores (corrida_id, numero, codigo)
            SELECT :c, g, :cod || '-' || lpad(CAST(g AS text), 3, '0') FROM generate_series(CAST(:a AS integer), CAST(:b AS integer)) AS g
        """), {"c": corrida_id, "cod": codigo, "a": ahora + 1, "b": n})
    elif n < ahora:
        conn.execute(text("DELETE FROM my_tambores WHERE corrida_id = :c AND numero > :n"), {"c": corrida_id, "n": n})


def _suma_lotes(conn, corrida_id: int) -> Optional[float]:
    v = conn.execute(text("SELECT SUM(peso_con_dscto_kg) FROM my_corrida_lotes WHERE corrida_id = :c"), {"c": corrida_id}).scalar()
    return float(v) if v is not None else None


def _recalcular(conn, corrida_id: int, suma_antes: Optional[float]):
    """Mantiene al día la materia prima (si seguía igual a la suma de los lotes) y el rendimiento."""
    c = conn.execute(text("SELECT mp_kg, pt_kg, volumen_litros, densidad FROM my_corridas WHERE id = :i"), {"i": corrida_id}).first()
    mp = float(c.mp_kg) if c.mp_kg is not None else None
    suma = _suma_lotes(conn, corrida_id)
    if suma is not None and (mp is None or (suma_antes is not None and abs(mp - suma_antes) <= 0.5)):
        mp = round(suma, 2)
    elif suma is None and mp is not None and suma_antes is not None and abs(mp - suma_antes) <= 0.5:
        mp = None                                  # los lotes que la formaban quedaron sin kg
    pt = float(c.pt_kg) if c.pt_kg is not None else None
    rend = round(pt / mp, 6) if pt and mp else None
    masa = round(float(c.volumen_litros) * float(c.densidad), 2) if c.volumen_litros and c.densidad else None
    conn.execute(text("UPDATE my_corridas SET mp_kg = :mp, rendimiento = :r, masa_jugo_kg = COALESCE(:m, masa_jugo_kg) WHERE id = :i"),
                 {"mp": mp, "r": rend, "m": masa, "i": corrida_id})


class OrdenCorridas(BaseModel):
    ids: List[int]


def guardar_orden(engine, ids: List[int]) -> dict:
    """El orden en que el usuario acomodó las tarjetas de Corridas (la primera = posición 1). Las que no vengan quedan sin lugar
    y se muestran arriba, por fecha."""
    unicos = list(dict.fromkeys(int(i) for i in ids))[:5000]
    with engine.begin() as conn:
        conn.execute(text("UPDATE my_corridas SET posicion = NULL"))
        if unicos:
            valores = ", ".join(f"({n}, {i})" for n, i in enumerate(unicos, 1))          # solo enteros: no hay nada que escapar
            conn.execute(text(f"UPDATE my_corridas c SET posicion = v.p FROM (VALUES {valores}) AS v(p, id) WHERE c.id = v.id"))
    return {"ok": True}


class Finalizacion(BaseModel):
    fecha_final: Optional[str] = None          # «2026-12-14T20:17»: la hora (de Lima) en que terminó la corrida


def _fecha_hora(txt: str) -> datetime:
    for formato in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(txt.strip(), formato)
        except ValueError:
            pass
    raise HTTPException(status_code=400, detail="La hora de término no es válida. Use el formato AAAA-MM-DD HH:MM.")


class DatosCorrida(BaseModel):
    nombre: Optional[str] = None              # vacío = el nombre que sale de la fecha y el tipo («19-Dic-JCC»)
    tipo_proceso: Optional[str] = None
    fecha_inicio: Optional[str] = None        # «2026-12-19T08:30»
    fecha_final: Optional[str] = None


def cambiar_datos(engine, corrida_id: int, p: DatosCorrida) -> dict:
    """Corrige el nombre, el tipo de proceso, la hora de inicio y, si la corrida ya está finalizada, la de fin. Una hora vacía se borra.
    El código del lote de producto terminado (el de los tambores) no cambia nunca."""
    tipo = (p.tipo_proceso or "").strip().upper() or None
    if tipo and tipo not in TIPOS:
        raise HTTPException(status_code=400, detail="Elija el tipo de proceso: JSA, JCC o JSC.")
    nombre = re.sub(r"\s+", " ", (p.nombre or "").strip())
    if len(nombre) > 60:
        raise HTTPException(status_code=400, detail="El nombre es demasiado largo (máximo 60 letras).")
    with engine.begin() as conn:
        c = conn.execute(text("SELECT id, fecha, estado, codigo_lote_pt FROM my_corridas WHERE id = :i"), {"i": corrida_id}).first()
        if c is None:
            raise HTTPException(status_code=404, detail="Esa corrida no existe.")
        if nombre and nombre == maracuya.nombre_de_codigo(c.codigo_lote_pt):
            nombre = ""                                                  # es el de siempre: no hace falta guardarlo aparte
        if nombre and conn.execute(text("SELECT 1 FROM my_corridas WHERE id <> :i AND lower(COALESCE(NULLIF(nombre_manual, ''), '')) = lower(:n)"),
                                   {"i": corrida_id, "n": nombre}).first():
            raise HTTPException(status_code=409, detail=f"Ya hay otra corrida llamada «{nombre}». Cambie el nombre.")
        conn.execute(text("UPDATE my_corridas SET nombre_manual = :n" + (", tipo_proceso = :t" if tipo else "") + " WHERE id = :i"),
                     {"n": nombre or None, "t": tipo, "i": corrida_id})
        inicio = _fecha_hora(p.fecha_inicio) if (p.fecha_inicio or "").strip() else None
        final = _fecha_hora(p.fecha_final) if (p.fecha_final or "").strip() and c.estado == "cerrada" else None
        limite = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=5) + timedelta(days=1)
        for h, etq in ((inicio, "inicio"), (final, "fin")):
            if h and h > limite:
                raise HTTPException(status_code=400, detail=f"La hora de {etq} no puede estar en el futuro.")
        if inicio and final and final < inicio:
            raise HTTPException(status_code=400, detail="La hora de fin no puede ser anterior a la de inicio.")
        if c.estado == "cerrada":
            conn.execute(text("UPDATE my_corridas SET fecha_inicio = :a, fecha_final = :b WHERE id = :i"), {"a": inicio, "b": final, "i": corrida_id})
        else:
            conn.execute(text("UPDATE my_corridas SET fecha_inicio = :a WHERE id = :i"), {"a": inicio, "i": corrida_id})
    return {"ok": True}


def cambiar_estado(engine, corrida_id: int, estado: str, fecha_final: Optional[str] = None) -> dict:
    """Finalizar («cerrada», con la hora de término si se conoce) o reabrir («abierta», se borra esa hora) una corrida."""
    with engine.begin() as conn:
        c = _existe(conn, corrida_id)
        final = None
        if estado == "cerrada" and fecha_final:
            final = _fecha_hora(fecha_final)
            inicio = datetime.combine(c.fecha, datetime.min.time())
            if final < inicio:
                raise HTTPException(status_code=400, detail="La hora de término no puede ser anterior al día de la corrida.")
            anotado = conn.execute(text("SELECT fecha_inicio FROM my_corridas WHERE id = :i"), {"i": corrida_id}).scalar()
            if anotado and final < anotado:
                raise HTTPException(status_code=400, detail="La hora de fin no puede ser anterior a la de inicio.")
            if final > datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=5) + timedelta(days=1):
                raise HTTPException(status_code=400, detail="La hora de término no puede estar en el futuro.")
        conn.execute(text("UPDATE my_corridas SET estado = :e, fecha_final = :f WHERE id = :i"), {"e": estado, "f": final, "i": corrida_id})
    return {"ok": True, "estado": estado}


def _existe(conn, corrida_id: int):
    c = conn.execute(text("SELECT id, hoja, codigo_lote_pt, fecha FROM my_corridas WHERE id = :i"), {"i": corrida_id}).first()
    if c is None:
        raise HTTPException(status_code=404, detail="Esa corrida no existe.")
    return c


# ---------------------------------------------------------------------------
# operaciones
# ---------------------------------------------------------------------------
def crear_corrida(engine, p: CorridaNueva) -> dict:
    tipo = (p.tipo_proceso or "").strip().upper()
    if tipo not in TIPOS:
        raise HTTPException(status_code=400, detail="Elija el tipo de proceso: JSA, JCC o JSC.")
    fecha = _fecha(p.fecha, "La fecha de la corrida")
    if fecha is None:
        raise HTTPException(status_code=400, detail="Indique la fecha de la corrida.")
    variante = "ORG NP" if (p.variante or "").strip() else None
    campos = validar_campos(p, solo_indicados=False)
    if len(p.lotes) > MAX_LOTES:
        raise HTTPException(status_code=400, detail=f"Una corrida admite hasta {MAX_LOTES} lotes.")
    lotes = [validar_lote(l) for l in p.lotes]
    numeros = [l["lote_numero"] for l in lotes]
    repetidos = sorted({n for n in numeros if numeros.count(n) > 1})
    if repetidos:
        raise HTTPException(status_code=400, detail=f"El lote {repetidos[0]} está repetido dentro de la corrida.")
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 727003})           # dos altas a la vez no se pisan el código
        usados = {r.codigo_lote_pt for r in conn.execute(text("SELECT codigo_lote_pt FROM my_corridas WHERE fecha = :f AND tipo_proceso = :t"), {"f": fecha, "t": tipo})}
        k = len(usados) + 1
        while maracuya.codigo_lote_pt(fecha, tipo, k) in usados:
            k += 1
        codigo = maracuya.codigo_lote_pt(fecha, tipo, k)
        pedida = _texto(p.hoja, 60)
        if pedida:
            if conn.execute(text("SELECT 1 FROM my_corridas WHERE lower(hoja) = lower(:h)"), {"h": pedida}).first():
                raise HTTPException(status_code=409, detail=f"Ya existe una corrida llamada «{pedida}». Cambie el nombre.")
            hoja = pedida
        else:
            hojas = {r.hoja for r in conn.execute(text("SELECT hoja FROM my_corridas WHERE fecha = :f"), {"f": fecha})}
            j = k
            while nombre_hoja(fecha, tipo, variante, j) in hojas:
                j += 1
            hoja = nombre_hoja(fecha, tipo, variante, j)
        mp = campos["mp_kg"] if campos["mp_kg"] is not None else (round(sum(l["peso_con_dscto_kg"] or 0 for l in lotes), 2) or None)
        pt = campos["pt_kg"]
        valores = {**campos, "hoja": hoja, "fecha": fecha, "tipo_proceso": tipo, "variante": variante, "codigo_lote_pt": codigo, "mp_kg": mp,
                   "rendimiento": round(pt / mp, 6) if pt and mp else None,
                   "masa_jugo_kg": round(campos["volumen_litros"] * campos["densidad"], 2) if campos["volumen_litros"] and campos["densidad"] else None}
        cols = ["hoja", "fecha", "tipo_proceso", "variante", "codigo_lote_pt", "mp_kg", "horas_pulpeado", "volumen_litros", "tambores",
                "peso_tambor_kg", "pt_kg", "rendimiento", "brix_tk", "densidad", "masa_jugo_kg", "semilla_kg", "cascara_kg", "estado"]
        valores["estado"] = "abierta"                  # una corrida nueva queda en curso hasta que se finalice
        cid = conn.execute(text(f"INSERT INTO my_corridas ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)}) RETURNING id"),
                           {c: valores[c] for c in cols}).scalar_one()
        for i, l in enumerate(lotes, 1):
            _insertar_lote(conn, cid, i, l)
        _sync_tambores(conn, cid, codigo, campos["tambores"])
    return {"id": cid, "hoja": hoja, "nombre": maracuya.nombre_de_codigo(codigo), "codigo_lote_pt": codigo}


def _insertar_lote(conn, corrida_id: int, orden: int, l: dict):
    cols = ["lote_numero", "grp", "fecha_ingreso", "procedencia", "distrito", "proveedor", "peso_neto_kg", "mallas", "peso_con_dscto_kg",
            "brix_recepcion", "brix_linea", "pct_dscto", "kg_dscto", "precio"]
    return conn.execute(text(f"INSERT INTO my_corrida_lotes (corrida_id, orden, {', '.join(cols)}) VALUES (:corrida_id, :orden, {', '.join(':' + c for c in cols)}) RETURNING id"),
                        {**{c: l[c] for c in cols}, "corrida_id": corrida_id, "orden": orden}).scalar_one()


def actualizar_corrida(engine, corrida_id: int, p: CorridaCampos) -> dict:
    campos = validar_campos(p, solo_indicados=True)
    if not campos:
        raise HTTPException(status_code=400, detail="No hay ningún dato para cambiar.")
    with engine.begin() as conn:
        c = _existe(conn, corrida_id)
        sets = ", ".join(f"{k} = :{k}" for k in campos)
        conn.execute(text(f"UPDATE my_corridas SET {sets} WHERE id = :i"), {**campos, "i": corrida_id})
        if "tambores" in campos:
            _sync_tambores(conn, corrida_id, c.codigo_lote_pt, campos["tambores"])
        _recalcular(conn, corrida_id, None)       # lo escrito a mano manda; la materia prima solo se completa sola si se deja vacía
    return {"ok": True}


def borrar_corrida(engine, corrida_id: int) -> dict:
    with engine.begin() as conn:
        _existe(conn, corrida_id)
        conn.execute(text("DELETE FROM my_corridas WHERE id = :i"), {"i": corrida_id})        # los lotes y tambores se van en cascada
    return {"ok": True}


def detalle_corrida(conn, corrida_id: int) -> dict:
    """La corrida con todos sus campos y sus lotes (con el id de cada fila), lista para editarla."""
    c = conn.execute(text(f"SELECT {maracuya._CAMPOS_CORRIDA} FROM my_corridas c WHERE c.id = :i"), {"i": corrida_id}).first()
    if c is None:
        raise HTTPException(status_code=404, detail="Esa corrida no existe.")
    lotes = conn.execute(text("""
        SELECT id, orden, lote_numero, grp, fecha_ingreso, procedencia, distrito, proveedor, peso_neto_kg, mallas, peso_con_dscto_kg,
               brix_recepcion, brix_linea, pct_dscto, kg_dscto, precio
        FROM my_corrida_lotes WHERE corrida_id = :i ORDER BY lote_numero, id
    """), {"i": corrida_id}).fetchall()
    corrida = maracuya._corrida_dict(c)
    ls = [maracuya._corrida_dict(l) for l in lotes]
    return {"corrida": corrida, "lotes": ls, "alertas": maracuya._alertas(corrida, ls)}


def agregar_lote(engine, corrida_id: int, p: LoteEntrada) -> dict:
    l = validar_lote(p)
    with engine.begin() as conn:
        _existe(conn, corrida_id)
        if conn.execute(text("SELECT 1 FROM my_corrida_lotes WHERE corrida_id = :c AND lote_numero = :n"), {"c": corrida_id, "n": l["lote_numero"]}).first():
            raise HTTPException(status_code=409, detail=f"El lote {l['lote_numero']} ya está en esta corrida. Corríjalo en lugar de agregarlo otra vez.")
        total = conn.execute(text("SELECT COUNT(*), COALESCE(MAX(orden), 0) FROM my_corrida_lotes WHERE corrida_id = :c"), {"c": corrida_id}).first()
        if total[0] >= MAX_LOTES:
            raise HTTPException(status_code=400, detail=f"Una corrida admite hasta {MAX_LOTES} lotes.")
        suma = _suma_lotes(conn, corrida_id)
        nuevo = _insertar_lote(conn, corrida_id, total[1] + 1, l)
        _recalcular(conn, corrida_id, suma)
    return {"id": nuevo}


def cambiar_lote(engine, corrida_id: int, fila_id: int, p: LoteEntrada) -> dict:
    l = validar_lote(p)
    with engine.begin() as conn:
        _existe(conn, corrida_id)
        if conn.execute(text("SELECT 1 FROM my_corrida_lotes WHERE id = :i AND corrida_id = :c"), {"i": fila_id, "c": corrida_id}).first() is None:
            raise HTTPException(status_code=404, detail="Ese lote no está en la corrida.")
        if conn.execute(text("SELECT 1 FROM my_corrida_lotes WHERE corrida_id = :c AND lote_numero = :n AND id <> :i"), {"c": corrida_id, "n": l["lote_numero"], "i": fila_id}).first():
            raise HTTPException(status_code=409, detail=f"El lote {l['lote_numero']} ya está en esta corrida.")
        suma = _suma_lotes(conn, corrida_id)
        cols = ["lote_numero", "grp", "fecha_ingreso", "procedencia", "distrito", "proveedor", "peso_neto_kg", "mallas", "peso_con_dscto_kg",
                "brix_recepcion", "brix_linea", "pct_dscto", "kg_dscto", "precio"]
        conservar = ("precio", "grp")            # el formulario no los pide: si no vienen, se queda lo que había
        sets = ", ".join(f"{c} = COALESCE(:{c}, {c})" if c in conservar else f"{c} = :{c}" for c in cols)
        conn.execute(text(f"UPDATE my_corrida_lotes SET {sets} WHERE id = :i"), {**{c: l[c] for c in cols}, "i": fila_id})
        _recalcular(conn, corrida_id, suma)
    return {"ok": True}


class Descuento(BaseModel):
    id: int                                  # la fila del lote en la corrida
    pct: Optional[float] = None              # porcentaje (5 = 5 %); None = sin descuento


class Descuentos(BaseModel):
    descuentos: List[Descuento]


def calcular_descuento(neto: float, pct: Optional[float]):
    """(kg de descuento, fracción, peso con descuento) a partir del porcentaje, como en la hoja de planta."""
    if pct is None:
        return None, None, round(neto, 2)
    kg = round(neto * pct / 100, 2)
    return kg, round(pct / 100, 6), round(neto - kg, 2)


def guardar_descuentos(engine, corrida_id: int, p: Descuentos) -> dict:
    """Los descuentos de varios lotes de una corrida, de una sola vez (o se guardan todos o ninguno)."""
    if not p.descuentos or len(p.descuentos) > MAX_LOTES:
        raise HTTPException(status_code=400, detail="No hay ningún descuento para guardar.")
    pedidos = {d.id: _num(d.pct, "El descuento (%)", 0, 100, 4) for d in p.descuentos}
    with engine.begin() as conn:
        _existe(conn, corrida_id)
        filas = {f.id: f for f in conn.execute(text("SELECT id, lote_numero, peso_neto_kg FROM my_corrida_lotes WHERE corrida_id = :c"), {"c": corrida_id})}
        suma = _suma_lotes(conn, corrida_id)
        for fila_id, pct in pedidos.items():
            f = filas.get(fila_id)
            if f is None:
                raise HTTPException(status_code=404, detail="Uno de los lotes ya no está en la corrida. Actualice la página.")
            if f.peso_neto_kg is None:
                raise HTTPException(status_code=400, detail=f"El lote {f.lote_numero} tiene el peso pendiente: regístrelo antes de ponerle descuento.")
            kg, fraccion, con = calcular_descuento(float(f.peso_neto_kg), pct)
            conn.execute(text("UPDATE my_corrida_lotes SET kg_dscto = :k, pct_dscto = :p, peso_con_dscto_kg = :c WHERE id = :i"),
                         {"k": kg, "p": fraccion, "c": con, "i": fila_id})
        _recalcular(conn, corrida_id, suma)
    return {"ok": True, "lotes": len(pedidos)}


def quitar_lote(engine, corrida_id: int, fila_id: int) -> dict:
    with engine.begin() as conn:
        _existe(conn, corrida_id)
        suma = _suma_lotes(conn, corrida_id)
        if conn.execute(text("DELETE FROM my_corrida_lotes WHERE id = :i AND corrida_id = :c"), {"i": fila_id, "c": corrida_id}).rowcount == 0:
            raise HTTPException(status_code=404, detail="Ese lote no está en la corrida.")
        _recalcular(conn, corrida_id, suma)
    return {"ok": True}


def ficha_lote(conn, numero: int) -> dict:
    """Lo último que se sabe de un lote de fruta (para completar el formulario al volver a usarlo en otra corrida)."""
    f = conn.execute(text("""
        SELECT l.grp, l.fecha_ingreso, l.procedencia, l.distrito, l.proveedor, l.peso_neto_kg, l.brix_recepcion, l.precio, c.hoja, c.codigo_lote_pt, c.fecha,
               (SELECT COUNT(*) FROM my_corrida_lotes x WHERE x.lote_numero = l.lote_numero) AS usos
        FROM my_corrida_lotes l JOIN my_corridas c ON c.id = l.corrida_id
        WHERE l.lote_numero = :n ORDER BY c.fecha DESC, c.id DESC, l.orden DESC LIMIT 1
    """), {"n": numero}).first()
    import maracuya_recepcion
    brix_rec, brix_linea = maracuya_recepcion.brix_de(conn, numero)          # el Brix de línea sale de la hoja de Brix
    if f is None:
        h = maracuya_recepcion.ficha(conn, numero)          # ¿está en la hoja de recepción de Google?
        if h is None:
            return {"existe": False, "numero": numero}
        return {"existe": True, "numero": numero, "origen": "hoja", "usos": 0, "grp": None, "distrito": None, "precio": None,
                "fecha_ingreso": h["fecha_ingreso"], "procedencia": h["procedencia"], "proveedor": h["proveedor"],
                "peso_neto_kg": h["peso_neto_kg"], "brix_recepcion": h["brix_recepcion"] if h["brix_recepcion"] is not None else brix_rec, "brix_linea": brix_linea,
                "mallas": h["mallas"], "peso_hoja_kg": h["peso_neto_kg"], "usado_kg": 0.0,
                "estado": h["estado"], "saldo_kg": h["saldo_kg"], "ubicacion": h["ubicacion"]}
    d = maracuya._corrida_dict(f)
    h = maracuya_recepcion.ficha(conn, numero)          # su peso total en la hoja y cuánto ya se registró en corridas
    usado = conn.execute(text("SELECT SUM(peso_neto_kg) FROM my_corrida_lotes WHERE lote_numero = :n"), {"n": numero}).scalar()
    return {"existe": True, "numero": numero, **d, "brix_linea": brix_linea,
            "peso_hoja_kg": h["peso_neto_kg"] if h else None, "usado_kg": float(usado or 0)}
