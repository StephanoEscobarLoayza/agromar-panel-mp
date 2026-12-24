"""Campaña maracuyá: lista de productos de una corrida (igual que la de naranja).

Cada corrida puede tener varios productos de salida: el principal («Jugo Concentrado Congelado Maracuyá Convencional», en tambores) y los que se escriban con «Otro»
(saldo, enjuague, cilindro de aroma, etc.). Cada uno lleva tambores, peso del tambor, kilos, litros y observaciones, y una marca
«Cuenta como producto terminado (PT)».

Lo que cuenta como PT se suma y pasa a la corrida (producto terminado, tambores, peso del tambor y rendimiento); lo que no cuenta
(enjuague, saldo, aroma…) queda anotado aparte. Nada de esto toca las tablas de naranja.
"""
import math
from typing import Optional

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import text

MAX_POR_CORRIDA = 30

_DDL = [
    """CREATE TABLE IF NOT EXISTS my_corrida_productos (
        id             SERIAL PRIMARY KEY,
        corrida_id     INTEGER NOT NULL REFERENCES my_corridas(id) ON DELETE CASCADE,
        producto       TEXT NOT NULL,
        tambores       NUMERIC(8,2),
        peso_tambor_kg NUMERIC(8,2),
        pt_kg          NUMERIC(10,2),
        volumen_litros NUMERIC(10,2),
        cuenta_como_pt BOOLEAN NOT NULL DEFAULT TRUE,
        observaciones  TEXT,
        creado_en      TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS my_corrida_productos_corrida_idx ON my_corrida_productos (corrida_id)",
]
_listo = False


def asegurar_tablas(engine) -> None:
    """Crea la tabla la primera vez que se usa (no hace falta correr ningún script en cada PC)."""
    global _listo
    if _listo:
        return
    with engine.begin() as conn:
        if not conn.execute(text("SELECT to_regclass('public.my_corrida_productos') IS NOT NULL")).scalar():
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7461004})
            for sentencia in _DDL:
                conn.execute(text(sentencia))
    _listo = True


class DatosProducto(BaseModel):
    producto: str
    tambores: Optional[float] = None          # normalmente entero; a veces queda un tambor a medio llenar (3.5)
    peso_tambor_kg: Optional[float] = None
    pt_kg: Optional[float] = None             # si no se indica, sale de tambores × peso del tambor
    volumen_litros: Optional[float] = None
    cuenta_como_pt: bool = True
    observaciones: Optional[str] = ""


def _num(v, etiqueta: str, tope: float, dec: int = 2):
    if v is None:
        return None
    if v != v or v < 0 or v > tope:
        raise HTTPException(status_code=400, detail=f"{etiqueta} debe estar entre 0 y {tope:,.0f}.")
    return round(float(v), dec)


def _validar(p: DatosProducto) -> dict:
    nombre = (p.producto or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="Escriba el nombre del producto.")
    if len(nombre) > 80:
        raise HTTPException(status_code=400, detail="El nombre del producto es demasiado largo (máximo 80 letras).")
    tambores = _num(p.tambores, "Los tambores", 1000)
    peso = _num(p.peso_tambor_kg, "El peso del tambor", 2000)
    pt = _num(p.pt_kg, "Los kilos", 500000)
    litros = _num(p.volumen_litros, "El volumen", 500000)
    if pt is None and tambores and peso:
        pt = round(tambores * peso, 2)
    if not ((tambores or 0) > 0 or (pt or 0) > 0 or (litros or 0) > 0):
        raise HTTPException(status_code=400, detail="Escriba al menos los tambores, los kilos o los litros.")
    obs = (p.observaciones or "").strip()[:200] or None
    return {"producto": nombre, "tambores": tambores, "peso_tambor_kg": peso, "pt_kg": pt, "volumen_litros": litros,
            "cuenta_como_pt": bool(p.cuenta_como_pt), "observaciones": obs}


def _fila(f) -> dict:
    def n(v):
        return float(v) if v is not None else None
    return {"id": f.id, "corrida_id": f.corrida_id, "producto": f.producto, "tambores": n(f.tambores), "peso_tambor_kg": n(f.peso_tambor_kg),
            "pt_kg": n(f.pt_kg), "volumen_litros": n(f.volumen_litros), "cuenta_como_pt": f.cuenta_como_pt, "observaciones": f.observaciones}


def por_corridas(conn, ids) -> dict:
    """Los productos de varias corridas de una vez: {corrida_id: [producto, ...]}."""
    ids = list(ids)
    if not ids or not conn.execute(text("SELECT to_regclass('public.my_corrida_productos') IS NOT NULL")).scalar():
        return {}
    filas = conn.execute(text("""
        SELECT id, corrida_id, producto, tambores, peso_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt, observaciones
        FROM my_corrida_productos WHERE corrida_id = ANY(:ids) ORDER BY cuenta_como_pt DESC, id
    """), {"ids": ids}).fetchall()
    salida: dict = {}
    for f in filas:
        salida.setdefault(f.corrida_id, []).append(_fila(f))
    return salida


def listar(conn, corrida_id: int) -> list:
    return por_corridas(conn, [corrida_id]).get(corrida_id, [])


def _pasar_a_la_corrida(conn, corrida_id: int, habia_antes: bool) -> None:
    """Lo que cuenta como PT se suma en la corrida: producto terminado, tambores, peso del tambor y rendimiento."""
    import maracuya_registro as reg
    contados = conn.execute(text("""
        SELECT COALESCE(SUM(pt_kg), 0) AS pt, COALESCE(SUM(tambores), 0) AS tambores, COUNT(*) AS n
        FROM my_corrida_productos WHERE corrida_id = :c AND cuenta_como_pt
    """), {"c": corrida_id}).first()
    if contados.n == 0 and not habia_antes:
        return                                         # nunca hubo productos: lo escrito en «Resultado» se respeta
    pt = float(contados.pt) or None
    tambores = float(contados.tambores)
    n = math.ceil(tambores) if tambores > 0 else None
    peso = round(pt / tambores, 2) if pt and tambores > 0 else None
    conn.execute(text("UPDATE my_corridas SET pt_kg = :pt, tambores = :n, peso_tambor_kg = :p WHERE id = :i"),
                 {"pt": pt, "n": n, "p": peso, "i": corrida_id})
    codigo = conn.execute(text("SELECT codigo_lote_pt FROM my_corridas WHERE id = :i"), {"i": corrida_id}).scalar()
    reg._sync_tambores(conn, corrida_id, codigo, n)
    reg._recalcular(conn, corrida_id, None)


def _corrida(conn, corrida_id: int):
    if conn.execute(text("SELECT 1 FROM my_corridas WHERE id = :i"), {"i": corrida_id}).first() is None:
        raise HTTPException(status_code=404, detail="No se encontró esa corrida.")


def _hay(conn, corrida_id: int) -> bool:
    return conn.execute(text("SELECT 1 FROM my_corrida_productos WHERE corrida_id = :c AND cuenta_como_pt LIMIT 1"), {"c": corrida_id}).first() is not None


def crear(engine, corrida_id: int, p: DatosProducto) -> dict:
    d = _validar(p)
    with engine.begin() as conn:
        _corrida(conn, corrida_id)
        if conn.execute(text("SELECT COUNT(*) FROM my_corrida_productos WHERE corrida_id = :i"), {"i": corrida_id}).scalar() >= MAX_POR_CORRIDA:
            raise HTTPException(status_code=400, detail=f"Una corrida admite hasta {MAX_POR_CORRIDA} productos.")
        antes = _hay(conn, corrida_id)
        pid = conn.execute(text("""
            INSERT INTO my_corrida_productos (corrida_id, producto, tambores, peso_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt, observaciones)
            VALUES (:c, :producto, :tambores, :peso_tambor_kg, :pt_kg, :volumen_litros, :cuenta_como_pt, :observaciones) RETURNING id
        """), {**d, "c": corrida_id}).scalar_one()
        _pasar_a_la_corrida(conn, corrida_id, antes)
    return {"id": pid, "ok": True}


def editar(engine, corrida_id: int, producto_id: int, p: DatosProducto) -> dict:
    d = _validar(p)
    with engine.begin() as conn:
        antes = _hay(conn, corrida_id)
        if conn.execute(text("""
            UPDATE my_corrida_productos SET producto = :producto, tambores = :tambores, peso_tambor_kg = :peso_tambor_kg, pt_kg = :pt_kg,
                   volumen_litros = :volumen_litros, cuenta_como_pt = :cuenta_como_pt, observaciones = :observaciones
            WHERE id = :id AND corrida_id = :c
        """), {**d, "id": producto_id, "c": corrida_id}).rowcount == 0:
            raise HTTPException(status_code=404, detail="No se encontró ese producto.")
        _pasar_a_la_corrida(conn, corrida_id, antes)
    return {"ok": True}


def borrar(engine, corrida_id: int, producto_id: int) -> dict:
    with engine.begin() as conn:
        antes = _hay(conn, corrida_id)
        if conn.execute(text("DELETE FROM my_corrida_productos WHERE id = :id AND corrida_id = :c"), {"id": producto_id, "c": corrida_id}).rowcount == 0:
            raise HTTPException(status_code=404, detail="No se encontró ese producto.")
        _pasar_a_la_corrida(conn, corrida_id, antes)
    return {"ok": True}
