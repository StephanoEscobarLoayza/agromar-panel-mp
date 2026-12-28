"""Campaña maracuyá: paradas (tiempos muertos) de una corrida.

Es lo mismo que las paradas de naranja (api.py), sobre las tablas de maracuyá (`my_paradas`, ligada a `my_corridas`):
turno, hora de inicio y de fin, área, tipo, equipo, falla, responsable, solución y recomendación.

Reglas que se cuidan (las mismas de naranja):
  * Una parada con `hora_fin` vacía sigue en curso; se cierra después con la hora local de la planta que manda el navegador
    (no se usa la hora del servidor: `hora_inicio` es hora «de pared» y el servidor suele correr en UTC).
  * Dos paradas de una misma corrida no se cruzan, salvo que la persona confirme registrarla igual.
  * Una parada que afectó a varias corridas en paralelo se escribe una sola vez y se guarda una fila por corrida, unidas por
    `grupo_id`: se editan, se cierran y se eliminan juntas (o solo en una, separándola del grupo).
Nada de esto toca las tablas de naranja.
"""
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from maracuya_dashboard import nombre_de_codigo

# En maracuyá los turnos se llaman 1 y 2; en la base se guardan como DÍA y NOCHE.
TURNOS = {"DÍA": "Turno 1", "NOCHE": "Turno 2"}
_COLS = "turno, area_proceso, tipo_parada, equipo_afectado, descripcion_falla, responsable_solucion, solucion_obs, recomendacion"
_DURACION = "CASE WHEN {a}.hora_fin IS NULL THEN NULL ELSE ROUND(EXTRACT(EPOCH FROM ({a}.hora_fin - {a}.hora_inicio)) / 60) END"


# ---------------------------------------------------------------------------
# entradas
# ---------------------------------------------------------------------------
class DatosParada(BaseModel):
    turno: Optional[str] = None
    hora_inicio: str
    hora_fin: Optional[str] = None
    area_proceso: Optional[str] = None
    tipo_parada: Optional[str] = None
    equipo_afectado: Optional[str] = None
    descripcion_falla: Optional[str] = None
    responsable_solucion: Optional[str] = None
    solucion_obs: Optional[str] = None
    recomendacion: Optional[str] = None
    forzar: bool = False      # la persona confirmó registrarla aunque se cruce con otra parada de la misma corrida
    solo_esta: bool = False   # al editar una parada compartida: cambiarla solo en esta corrida (la separa de las demás)


class NuevaParada(DatosParada):
    corrida_id: int
    tambien_corridas: List[int] = []     # otras corridas en paralelo a las que afectó la misma parada


class CerrarParada(BaseModel):
    hora_fin: str


# ---------------------------------------------------------------------------
# utilidades
# ---------------------------------------------------------------------------
def _instante(texto, campo: str) -> datetime:
    """Fecha y hora escritas como «2026-11-03T13:53» (hora local de la planta, tal cual las manda el navegador)."""
    try:
        return datetime.fromisoformat(str(texto))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"La {campo} no es válida.")


def _hm(valor) -> str:
    return valor.strftime("%d/%m %H:%M") if isinstance(valor, datetime) else "—"


def _pedir_confirmacion(mensaje: str) -> JSONResponse:
    """409 que la pantalla convierte en «¿Registrarla de todos modos?»; si la persona confirma, repite el envío con `forzar: true`."""
    return JSONResponse(status_code=409, content={"detail": mensaje, "requiere_confirmacion": True})


def _validar_horas(hora_inicio, hora_fin):
    ini = _instante(hora_inicio, "hora de inicio")
    if hora_fin and _instante(hora_fin, "hora de fin") < ini:
        raise HTTPException(status_code=400, detail="La hora de fin no puede ser anterior a la hora de inicio.")


def _params(p: DatosParada) -> dict:
    limpio = lambda s: (s.strip() or None) if isinstance(s, str) else s
    return {
        "turno": limpio(p.turno), "hora_inicio": p.hora_inicio, "hora_fin": p.hora_fin or None,
        "area_proceso": limpio(p.area_proceso), "tipo_parada": limpio(p.tipo_parada), "equipo_afectado": limpio(p.equipo_afectado),
        "descripcion_falla": limpio(p.descripcion_falla), "responsable_solucion": limpio(p.responsable_solucion),
        "solucion_obs": limpio(p.solucion_obs), "recomendacion": limpio(p.recomendacion),
    }


def _nombres(conn, ids) -> dict:
    """{id de corrida: nombre con el que se muestra} (el mismo «10-Jul-JCC» de todas las pantallas)."""
    return {r[0]: nombre_de_codigo(r[1], r[2], r[3]) for r in conn.execute(
        text("SELECT id, codigo_lote_pt, hoja, nombre_manual FROM my_corridas WHERE id = ANY(:ids)"), {"ids": list(ids)})}


def _solape(conn, corrida_id, hora_inicio, hora_fin, excluir_id=None):
    """Otra parada de la MISMA corrida que se cruza con esta (hora_fin vacía = sigue en curso): (inicio, fin) de la primera."""
    return conn.execute(text(
        """SELECT hora_inicio, hora_fin FROM my_paradas
           WHERE corrida_id = :c
             AND (CAST(:ex AS integer) IS NULL OR id <> CAST(:ex AS integer))
             AND hora_inicio < COALESCE(CAST(:fin AS timestamp), 'infinity'::timestamp)
             AND COALESCE(hora_fin, 'infinity'::timestamp) > CAST(:ini AS timestamp)
           ORDER BY hora_inicio LIMIT 1"""),
        {"c": corrida_id, "ex": excluir_id, "ini": hora_inicio, "fin": hora_fin or None}).fetchone()


def _aviso_de_cruce(cruce, corrida=None) -> JSONResponse:
    donde = f"en la corrida «{corrida}»" if corrida else "en la misma corrida"
    return _pedir_confirmacion(f"Esta parada se cruza con otra ya registrada {donde} ({_hm(cruce[0])} a {_hm(cruce[1]) if cruce[1] else 'en curso'}).")


def _miembros(conn, parada_id: int):
    """(fila, grupo_id, [(id, corrida_id), …]) de la parada y de las que comparten su grupo; solo ella si no es compartida."""
    fila = conn.execute(text("SELECT corrida_id, grupo_id FROM my_paradas WHERE id = :id"), {"id": parada_id}).fetchone()
    if fila is None:
        return None, None, []
    if fila.grupo_id is None:
        return fila, None, [(parada_id, fila.corrida_id)]
    return fila, fila.grupo_id, [(r[0], r[1]) for r in conn.execute(
        text("SELECT id, corrida_id FROM my_paradas WHERE grupo_id = :g ORDER BY id"), {"g": fila.grupo_id})]


def _error(e: Exception) -> HTTPException:
    if isinstance(e, IntegrityError):
        return HTTPException(status_code=409, detail="El dato hace referencia a una corrida que no existe, o no se puede guardar así.")
    return HTTPException(status_code=500, detail="No se pudo completar la operación. Intente nuevamente; si el problema continúa, avise al administrador.")


# ---------------------------------------------------------------------------
# operaciones
# ---------------------------------------------------------------------------
def listar(conn, corrida_id: int) -> list:
    filas = [dict(r._mapping) for r in conn.execute(text(
        f"SELECT p.id, p.corrida_id, p.hora_inicio, p.hora_fin, {', '.join('p.' + c.strip() for c in _COLS.split(','))}, p.creado_en, p.grupo_id, "
        f"{_DURACION.format(a='p')} AS duracion_minutos "
        "FROM my_paradas p WHERE p.corrida_id = :c ORDER BY p.hora_inicio DESC"), {"c": corrida_id})]
    grupos = sorted({f["grupo_id"] for f in filas if f["grupo_id"] is not None})
    otras = {}
    if grupos:
        for g, cid in conn.execute(text("SELECT grupo_id, corrida_id FROM my_paradas WHERE grupo_id = ANY(:g) AND corrida_id <> :c"),
                                   {"g": grupos, "c": corrida_id}):
            otras.setdefault(g, set()).add(cid)
        if otras:
            nombres = _nombres(conn, {c for s in otras.values() for c in s})
            otras = {g: " · ".join(sorted(nombres.get(c, f"corrida {c}") for c in cs)) for g, cs in otras.items()}
    for f in filas:
        f["tambien_en"] = otras.get(f["grupo_id"]) if f["grupo_id"] is not None else None
    return filas


def crear(engine, p: NuevaParada):
    if not p.hora_inicio:
        raise HTTPException(status_code=400, detail="La hora de inicio es obligatoria.")
    _validar_horas(p.hora_inicio, p.hora_fin)
    destinos = list(dict.fromkeys([p.corrida_id] + [int(x) for x in (p.tambien_corridas or [])]))
    try:
        with engine.begin() as conn:
            nombres = _nombres(conn, destinos)
            faltan = [c for c in destinos if c not in nombres]
            if faltan:
                raise HTTPException(status_code=404, detail=f"La corrida {faltan[0]} no existe.")
            if not p.forzar:
                for cid in destinos:
                    cruce = _solape(conn, cid, p.hora_inicio, p.hora_fin)
                    if cruce:
                        return _aviso_de_cruce(cruce, nombres[cid] if len(destinos) > 1 else None)
            ids = [conn.execute(text(
                """INSERT INTO my_paradas (corrida_id, turno, hora_inicio, hora_fin, area_proceso, tipo_parada,
                                           equipo_afectado, descripcion_falla, responsable_solucion, solucion_obs, recomendacion)
                   VALUES (:corrida_id, :turno, :hora_inicio, :hora_fin, :area_proceso, :tipo_parada,
                           :equipo_afectado, :descripcion_falla, :responsable_solucion, :solucion_obs, :recomendacion)
                   RETURNING id"""), {"corrida_id": cid, **_params(p)}).scalar() for cid in destinos]
            if len(ids) > 1:
                conn.execute(text("UPDATE my_paradas SET grupo_id = :g WHERE id = ANY(:ids)"), {"g": ids[0], "ids": ids})
        return {"id": ids[0], "ids": ids, "ok": True}
    except HTTPException:
        raise
    except Exception as e:
        if type(e).__name__ in ("OperationalError", "InterfaceError"):
            raise                                    # la conexión con la base: el manejador general responde «sin conexión»
        raise _error(e)


def cerrar(engine, parada_id: int, p: CerrarParada):
    """Marca el fin de una parada que sigue en curso. Si es compartida con otras corridas, se cierra en todas."""
    with engine.begin() as conn:
        inicio = conn.execute(text("SELECT hora_inicio FROM my_paradas WHERE id = :id AND hora_fin IS NULL"), {"id": parada_id}).scalar()
        if inicio is not None and _instante(p.hora_fin, "hora de fin") < inicio:
            raise HTTPException(status_code=400, detail=f"La hora de fin no puede ser anterior a la hora de inicio ({_hm(inicio)}).")
        _fila, _grupo, miembros = _miembros(conn, parada_id)
        r = conn.execute(text("UPDATE my_paradas SET hora_fin = :f WHERE id = ANY(:ids) AND hora_fin IS NULL RETURNING id"),
                         {"ids": [m[0] for m in miembros] or [parada_id], "f": p.hora_fin})
        if r.scalar() is None:
            raise HTTPException(status_code=404, detail="Parada no encontrada o ya estaba cerrada.")
    return {"ok": True}


def editar(engine, parada_id: int, p: DatosParada):
    """Edita una parada. Si es compartida con otras corridas en paralelo, el cambio se aplica a todas (salvo `solo_esta`)."""
    if not p.hora_inicio:
        raise HTTPException(status_code=400, detail="La hora de inicio es obligatoria.")
    _validar_horas(p.hora_inicio, p.hora_fin)
    try:
        with engine.begin() as conn:
            fila, grupo, miembros = _miembros(conn, parada_id)
            if fila is None:
                raise HTTPException(status_code=404, detail="Parada no encontrada.")
            if p.solo_esta:
                miembros = [(parada_id, fila.corrida_id)]
            nombres = _nombres(conn, [m[1] for m in miembros])
            if not p.forzar:
                for mid, cid in miembros:
                    cruce = _solape(conn, cid, p.hora_inicio, p.hora_fin, excluir_id=mid)
                    if cruce:
                        return _aviso_de_cruce(cruce, nombres.get(cid) if len(miembros) > 1 else None)
            for mid, _cid in miembros:
                r = conn.execute(text(
                    """UPDATE my_paradas SET turno = :turno, hora_inicio = :hora_inicio, hora_fin = :hora_fin,
                           area_proceso = :area_proceso, tipo_parada = :tipo_parada, equipo_afectado = :equipo_afectado,
                           descripcion_falla = :descripcion_falla, responsable_solucion = :responsable_solucion,
                           solucion_obs = :solucion_obs, recomendacion = :recomendacion
                       WHERE id = :id RETURNING id"""), {"id": mid, **_params(p)})
                if r.scalar() is None:
                    raise HTTPException(status_code=404, detail="Parada no encontrada.")
            if p.solo_esta and grupo is not None:        # se separa del grupo; si queda una sola, deja de ser compartida
                conn.execute(text("UPDATE my_paradas SET grupo_id = NULL WHERE id = :id"), {"id": parada_id})
                restantes = [r[0] for r in conn.execute(text("SELECT id FROM my_paradas WHERE grupo_id = :g"), {"g": grupo})]
                if len(restantes) == 1:
                    conn.execute(text("UPDATE my_paradas SET grupo_id = NULL WHERE id = :id"), {"id": restantes[0]})
    except HTTPException:
        raise
    except Exception as e:
        if type(e).__name__ in ("OperationalError", "InterfaceError"):
            raise
        raise _error(e)
    return {"ok": True}


def eliminar(engine, parada_id: int):
    """Elimina la parada; si es compartida con otras corridas en paralelo, se elimina de todas."""
    with engine.begin() as conn:
        fila, _grupo, miembros = _miembros(conn, parada_id)
        if fila is None:
            raise HTTPException(status_code=404, detail="Parada no encontrada.")
        conn.execute(text("DELETE FROM my_paradas WHERE id = ANY(:ids)"), {"ids": [m[0] for m in miembros]})
    return {"ok": True}


def filas_para_excel(conn, desde: date, hasta: date) -> list:
    """Las paradas que empezaron entre dos fechas (`hasta` cuenta el día completo), con el nombre de su corrida."""
    out = []
    for r in conn.execute(text(
            f"""SELECT c.codigo_lote_pt, c.hoja, c.nombre_manual, p.turno, p.hora_inicio, p.hora_fin, {_DURACION.format(a='p')} AS min_total,
                       p.area_proceso, p.tipo_parada, p.equipo_afectado, p.descripcion_falla,
                       p.responsable_solucion, p.solucion_obs, p.recomendacion
                FROM my_paradas p JOIN my_corridas c ON c.id = p.corrida_id
                WHERE p.hora_inicio >= :d AND p.hora_inicio < :h
                ORDER BY p.hora_inicio"""), {"d": desde, "h": hasta + timedelta(days=1)}):
        f = dict(r._mapping)
        f["corrida"] = nombre_de_codigo(f.pop("codigo_lote_pt"), f.pop("hoja"), f.pop("nombre_manual"))
        out.append(f)
    return out
