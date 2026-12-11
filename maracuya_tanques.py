"""Campaña maracuyá: medición de tanques (Brix, acidez y pH medidos con el refractómetro en cada tanque de una corrida).

Es lo mismo que la medición de tanques de naranja (api.py), sobre las tablas de maracuyá (`my_mediciones_tanque`, ligada a
`my_corridas`, y `my_tanque_lotes`, los lotes de fruta que alimentaron cada tanque, hasta MAX_LOTES_POR_TANQUE).

Reglas que se cuidan (las mismas de naranja):
  * Brix inicial, Brix final y acidez son obligatorios y mayores a 0; litros y pH son opcionales.
  * Un tanque con el mismo nombre en la misma corrida pide confirmación antes de registrarse otra vez.
  * Un tanque que se registra tarde («TK12» cuando ya están el TK11 y el TK13) queda en su lugar, ordenado por número.
  * Los lotes de un tanque deben existir en alguna corrida de maracuyá (las corridas en paralelo comparten lotes).
Nada de esto toca las tablas de naranja.
"""
import re
from datetime import timedelta
from typing import List, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

MAX_LOTES_POR_TANQUE = 15

_DDL = [
    """CREATE TABLE IF NOT EXISTS my_mediciones_tanque (
        id            SERIAL PRIMARY KEY,
        corrida_id    INTEGER NOT NULL REFERENCES my_corridas(id) ON DELETE CASCADE,
        tanque        TEXT NOT NULL,
        litros        NUMERIC(10,2),
        brix_inicial  NUMERIC(5,2),
        brix_final    NUMERIC(5,2) NOT NULL CHECK (brix_final > 0),
        acidez        NUMERIC(5,3) NOT NULL CHECK (acidez > 0),
        ph            NUMERIC(4,2),
        observaciones TEXT,
        creado_en     TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS my_mediciones_tanque_corrida_idx ON my_mediciones_tanque (corrida_id)",
    """CREATE TABLE IF NOT EXISTS my_tanque_lotes (
        medicion_id INTEGER NOT NULL REFERENCES my_mediciones_tanque(id) ON DELETE CASCADE,
        lote_numero INTEGER NOT NULL,
        PRIMARY KEY (medicion_id, lote_numero)
    )""",
]
_listo = False


def asegurar_tablas(engine) -> None:
    """Crea las dos tablas la primera vez que se usan (no hace falta correr ningún script en cada PC)."""
    global _listo
    if _listo:
        return
    with engine.begin() as conn:
        ya = conn.execute(text("SELECT to_regclass('public.my_mediciones_tanque') IS NOT NULL "
                               "AND to_regclass('public.my_tanque_lotes') IS NOT NULL")).scalar()
        if not ya:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7461002})
            for sentencia in _DDL:
                conn.execute(text(sentencia))
    _listo = True


# ---------------------------------------------------------------------------
# entradas
# ---------------------------------------------------------------------------
class DatosTanque(BaseModel):
    tanque: str
    litros: Optional[float] = None
    brix_inicial: float
    brix_final: float
    acidez: float
    ph: Optional[float] = None
    observaciones: Optional[str] = ""
    lotes: Optional[List[int]] = None      # None = no tocar los lotes; [] = quitarlos todos


class NuevoTanque(DatosTanque):
    corrida_id: int
    forzar: bool = False                   # la persona confirmó registrarlo aunque ya haya un tanque con ese nombre en la corrida


# ---------------------------------------------------------------------------
# utilidades
# ---------------------------------------------------------------------------
def _validar(p: DatosTanque) -> str:
    tanque = p.tanque.strip()
    if not tanque:
        raise HTTPException(status_code=400, detail="Escriba qué tanque es (por ejemplo, TK1).")
    if p.brix_inicial <= 0:
        raise HTTPException(status_code=400, detail="El Brix inicial debe ser mayor a 0.")
    if p.brix_final <= 0:
        raise HTTPException(status_code=400, detail="El Brix final debe ser mayor a 0.")
    if p.acidez <= 0:
        raise HTTPException(status_code=400, detail="La acidez debe ser mayor a 0.")
    if p.litros is not None and p.litros < 0:
        raise HTTPException(status_code=400, detail="Los litros no pueden ser negativos.")
    return tanque


def numero_tanque(nombre) -> Optional[int]:
    """Número de un tanque escrito como «TK12» o «tk 12»; None si el nombre no tiene ese formato."""
    m = re.fullmatch(r"\s*TK\s*0*(\d+)\s*", str(nombre or ""), re.IGNORECASE)
    return int(m.group(1)) if m else None


def instante_para_tanque(numero, vecinos):
    """Hora de registro con la que un tanque olvidado queda ordenado por número entre los de su corrida (a mitad de camino entre
    el anterior y el siguiente). `vecinos` = [(nombre, hora)]. None si no hay ningún tanque con número mayor (se registra «ahora»)."""
    previo = siguiente = None
    for nombre, hora in vecinos:
        n = numero_tanque(nombre)
        if n is None or n == numero:
            continue
        if n < numero and (previo is None or n > previo[0]):
            previo = (n, hora)
        if n > numero and (siguiente is None or n < siguiente[0]):
            siguiente = (n, hora)
    if siguiente is None:
        return None
    if previo is not None and previo[1] < siguiente[1]:
        return previo[1] + (siguiente[1] - previo[1]) / 2
    return siguiente[1] - timedelta(minutes=1)


def _guardar_lotes(conn, medicion_id: int, lotes: List[int]) -> None:
    nums = list(dict.fromkeys(int(x) for x in lotes))
    if len(nums) > MAX_LOTES_POR_TANQUE:
        raise HTTPException(status_code=400, detail=f"Un tanque puede tener como máximo {MAX_LOTES_POR_TANQUE} lotes.")
    conn.execute(text("DELETE FROM my_tanque_lotes WHERE medicion_id = :m"), {"m": medicion_id})
    if not nums:
        return
    existentes = {r[0] for r in conn.execute(text("SELECT DISTINCT lote_numero FROM my_corrida_lotes WHERE lote_numero = ANY(:n)"), {"n": nums})}
    faltan = [n for n in nums if n not in existentes]
    if faltan:
        raise HTTPException(status_code=400, detail=f"El lote {faltan[0]} no está registrado en ninguna corrida de maracuyá.")
    conn.execute(text("INSERT INTO my_tanque_lotes (medicion_id, lote_numero) SELECT :m, x FROM unnest(CAST(:n AS integer[])) AS x"),
                 {"m": medicion_id, "n": nums})


def _error(e: Exception) -> HTTPException:
    if isinstance(e, IntegrityError):
        return HTTPException(status_code=409, detail="El dato hace referencia a una corrida que no existe, o no se puede guardar así.")
    return HTTPException(status_code=500, detail="No se pudo completar la operación. Intente nuevamente; si el problema continúa, avise al administrador.")


# ---------------------------------------------------------------------------
# operaciones
# ---------------------------------------------------------------------------
def listar(conn, corrida_id: int) -> list:
    filas = [dict(r._mapping) for r in conn.execute(text(
        "SELECT id, corrida_id, tanque, litros, brix_inicial, brix_final, acidez, ph, observaciones, creado_en, "
        "ROUND(brix_final / acidez, 2) AS ratio FROM my_mediciones_tanque WHERE corrida_id = :c ORDER BY creado_en ASC, id ASC"),
        {"c": corrida_id})]
    por_medicion = {}
    if filas:
        for r in conn.execute(text("SELECT medicion_id, lote_numero FROM my_tanque_lotes WHERE medicion_id = ANY(:m) ORDER BY lote_numero"),
                              {"m": [f["id"] for f in filas]}):
            por_medicion.setdefault(r.medicion_id, []).append(r.lote_numero)
    for f in filas:
        f["lotes"] = por_medicion.get(f["id"], [])
    return filas


def crear(engine, p: NuevoTanque):
    tanque = _validar(p)
    try:
        with engine.begin() as conn:
            if conn.execute(text("SELECT 1 FROM my_corridas WHERE id = :c"), {"c": p.corrida_id}).first() is None:
                raise HTTPException(status_code=404, detail=f"La corrida {p.corrida_id} no existe.")
            if not p.forzar:
                previo = conn.execute(text(
                    "SELECT litros, brix_inicial, brix_final FROM my_mediciones_tanque "
                    "WHERE corrida_id = :c AND upper(replace(tanque, ' ', '')) = :t ORDER BY id LIMIT 1"),
                    {"c": p.corrida_id, "t": tanque.upper().replace(" ", "")}).fetchone()
                if previo:
                    litros = f"{float(previo.litros):,.0f} L, " if previo.litros is not None else ""
                    return JSONResponse(status_code=409, content={
                        "detail": f"Ya hay un {tanque.upper()} registrado en esta corrida ({litros}Brix {float(previo.brix_inicial):g} a {float(previo.brix_final):g}).",
                        "requiere_confirmacion": True})
            numero = numero_tanque(tanque)
            hora = None
            if numero is not None:
                vecinos = [(v.tanque, v.creado_en) for v in conn.execute(
                    text("SELECT tanque, creado_en FROM my_mediciones_tanque WHERE corrida_id = :c"), {"c": p.corrida_id})]
                hora = instante_para_tanque(numero, vecinos)
            nuevo = conn.execute(text(
                "INSERT INTO my_mediciones_tanque (corrida_id, tanque, litros, brix_inicial, brix_final, acidez, ph, observaciones, creado_en) "
                "VALUES (:c, :t, :l, :bi, :bf, :a, :ph, :o, COALESCE(CAST(:h AS timestamptz), now())) RETURNING id"),
                {"c": p.corrida_id, "t": tanque, "l": p.litros, "bi": p.brix_inicial, "bf": p.brix_final, "a": p.acidez,
                 "ph": p.ph, "o": p.observaciones, "h": hora}).scalar()
            if p.lotes:
                _guardar_lotes(conn, nuevo, p.lotes)
        return {"id": nuevo, "ok": True}
    except HTTPException:
        raise
    except Exception as e:
        if type(e).__name__ in ("OperationalError", "InterfaceError"):
            raise
        raise _error(e)


def editar(engine, medicion_id: int, p: DatosTanque):
    tanque = _validar(p)
    try:
        with engine.begin() as conn:
            r = conn.execute(text(
                "UPDATE my_mediciones_tanque SET tanque = :t, litros = :l, brix_inicial = :bi, brix_final = :bf, acidez = :a, ph = :ph, "
                "observaciones = :o WHERE id = :id RETURNING id"),
                {"id": medicion_id, "t": tanque, "l": p.litros, "bi": p.brix_inicial, "bf": p.brix_final, "a": p.acidez,
                 "ph": p.ph, "o": p.observaciones})
            if r.scalar() is None:
                raise HTTPException(status_code=404, detail="Medición no encontrada.")
            if p.lotes is not None:
                _guardar_lotes(conn, medicion_id, p.lotes)
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        if type(e).__name__ in ("OperationalError", "InterfaceError"):
            raise
        raise _error(e)


def eliminar(engine, medicion_id: int):
    with engine.begin() as conn:
        if conn.execute(text("DELETE FROM my_mediciones_tanque WHERE id = :id RETURNING id"), {"id": medicion_id}).scalar() is None:
            raise HTTPException(status_code=404, detail="Medición no encontrada.")
    return {"ok": True}
