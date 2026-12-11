"""Campañas del panel: una por fruta y por temporada, con fecha de inicio y de fin (vacía mientras siga abierta).

No se numeran ni dependen del año: la de maracuyá puede empezar en diciembre y seguir en el año siguiente. Cada corrida pertenece a
la campaña en cuyas fechas cae, así que abrir o cerrar una campaña no toca ningún dato de producción.

  * Se guardan en la tabla `campanas` (se crea sola la primera vez, con las campañas que ya había).
  * Las pantallas leen la lista de /campanas-datos.js (ver web/campanas.js); el tablero las gestiona con /api/campanas.
  * Reglas: dos campañas de la misma fruta no pueden cruzarse en el tiempo, y solo una puede estar abierta a la vez.
"""
import json
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import text

# las frutas que ya tienen pantallas en el panel; las demás aún no se pueden abrir
FRUTAS = {"naranja": "Naranja", "maracuya": "Maracuyá"}

_LOCK_DDL = 727004
_DESDE, _HASTA = date(2020, 1, 1), date(2100, 12, 31)
_MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]
_DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

# Las campañas que ya existían cuando se creó la tabla (maracuyá 2026-I terminó el 11-sep; la de diciembre se supuso para el lunes 14).
_SEMILLA = [("naranja", date(2026, 7, 1), None), ("maracuya", date(2026, 1, 19), date(2026, 9, 11)), ("maracuya", date(2026, 12, 14), None)]

_tabla_lista = False


# ---------------------------------------------------------------------------
# reglas (funciones puras)
# ---------------------------------------------------------------------------
def hoy_peru() -> date:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date()


def estado(inicio: date, fin: Optional[date], hoy: date) -> str:
    """«proxima» (aún no empieza), «en_curso» o «finalizada»."""
    if inicio > hoy:
        return "proxima"
    return "en_curso" if fin is None or fin >= hoy else "finalizada"


def etiqueta(inicio: date, fin: Optional[date]) -> str:
    """Nombre a partir de las fechas: «Ene – Set 2026», «Dic 2026 – Mar 2027» o, si sigue abierta, «Desde dic 2026»."""
    if fin is None:
        return f"Desde {_MESES[inicio.month - 1].lower()} {inicio.year}"
    if inicio.year == fin.year:
        return f"{_MESES[inicio.month - 1]} {inicio.year}" if inicio.month == fin.month else f"{_MESES[inicio.month - 1]} – {_MESES[fin.month - 1]} {inicio.year}"
    return f"{_MESES[inicio.month - 1]} {inicio.year} – {_MESES[fin.month - 1]} {fin.year}"


def fecha_corta(d: date) -> str:
    return f"{_DIAS[d.weekday()]} {d.day} {_MESES[d.month - 1].lower()}"


def leer_fecha(valor, nombre: str) -> date:
    try:
        d = datetime.strptime(str(valor or ""), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{nombre}: use una fecha válida (AAAA-MM-DD).")
    if not _DESDE <= d <= _HASTA:
        raise HTTPException(status_code=400, detail=f"{nombre}: la fecha no es razonable.")
    return d


def validar_sin_cruces(campanas: list, fruta: str, inicio: date, fin: Optional[date], ignorar_id: Optional[int] = None) -> None:
    """Una campaña no puede cruzarse con otra de la misma fruta (una campaña abierta llega «hasta siempre»)."""
    mi_fin = fin or date.max
    for c in campanas:
        if c["fruta"] != fruta or c["id"] == ignorar_id:
            continue
        otro_fin = c["fin"] or date.max
        if inicio <= otro_fin and c["inicio"] <= mi_fin:
            cuando = "sigue abierta" if c["fin"] is None else f"termina el {fecha_corta(c['fin'])}"
            raise HTTPException(
                status_code=409,
                detail=f"Se cruza con la campaña «{etiqueta(c['inicio'], c['fin'])}» de {FRUTAS.get(fruta, fruta)}, que {cuando}. "
                       + ("Finalícela primero." if c["fin"] is None else "Elija una fecha posterior."))


def fin_por_relevo(abierta: dict, ultima: Optional[date], inicio_nuevo: date, hoy: date) -> date:
    """Último día de la campaña abierta cuando otra la releva: el día anterior al primer día de la nueva.
    `ultima` es la fecha de su última corrida (None si no tiene): la nueva no puede empezar antes del día siguiente."""
    fruta = FRUTAS.get(abierta["fruta"], abierta["fruta"])
    nombre = etiqueta(abierta["inicio"], abierta["fin"])
    if estado(abierta["inicio"], abierta["fin"], hoy) == "proxima":
        raise HTTPException(status_code=409, detail=f"La campaña «{nombre}» de {fruta} todavía no empieza: cambie su fecha o quítela antes de abrir otra.")
    fin = inicio_nuevo - timedelta(days=1)
    if fin < abierta["inicio"]:
        raise HTTPException(status_code=400, detail=f"La campaña actual de {fruta} empezó el {fecha_corta(abierta['inicio'])}: la nueva debe empezar después.")
    if ultima and fin < ultima:
        raise HTTPException(status_code=409, detail=f"Hay corridas hasta el {fecha_corta(ultima)}: la campaña nueva no puede empezar antes del {fecha_corta(ultima + timedelta(days=1))}.")
    return fin


# ---------------------------------------------------------------------------
# base de datos
# ---------------------------------------------------------------------------
def asegurar_tabla(engine) -> None:
    global _tabla_lista
    if _tabla_lista:
        return
    with engine.begin() as conn:
        if not conn.execute(text("SELECT to_regclass('public.campanas') IS NOT NULL")).scalar():
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            conn.execute(text("""CREATE TABLE IF NOT EXISTS campanas (
                id      SERIAL PRIMARY KEY,
                fruta   TEXT NOT NULL,
                inicio  DATE NOT NULL,
                fin     DATE,
                creado  TIMESTAMPTZ NOT NULL DEFAULT now(),
                CHECK (fin IS NULL OR fin >= inicio)
            )"""))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS campanas_fruta_inicio ON campanas (fruta, inicio)"))
            if not conn.execute(text("SELECT 1 FROM campanas LIMIT 1")).first():          # solo la primera vez: las que ya había
                for fruta, ini, fin in _SEMILLA:
                    conn.execute(text("INSERT INTO campanas (fruta, inicio, fin) VALUES (:f, :i, :n)"), {"f": fruta, "i": ini, "n": fin})
    _tabla_lista = True


def _todas(conn) -> list:
    return [{"id": r.id, "fruta": r.fruta, "inicio": r.inicio, "fin": r.fin}
            for r in conn.execute(text("SELECT id, fruta, inicio, fin FROM campanas ORDER BY fruta, inicio"))]


def _una(conn, campana_id: int) -> dict:
    for c in _todas(conn):
        if c["id"] == campana_id:
            return c
    raise HTTPException(status_code=404, detail="Esa campaña no existe.")


def _actividad(conn, fruta: str, inicio: date, fin: Optional[date]) -> dict:
    """Cuántas corridas tiene la campaña, cuántas siguen abiertas y la fecha de la última (para proponer el día de cierre)."""
    if fruta == "naranja":
        tabla, col_fecha, col_ultima = "corridas", "fecha_inicio::date", "COALESCE(fecha_final, fecha_inicio)::date"
    elif fruta == "maracuya":
        tabla, col_fecha, col_ultima = "my_corridas", "fecha", "fecha"
    else:
        return {"corridas": None, "abiertas": None, "ultima": None}
    donde = f"{col_fecha} >= :i" + (f" AND {col_fecha} <= :f" if fin else "")
    par = {"i": inicio, **({"f": fin} if fin else {})}
    try:
        with conn.begin_nested():                       # si la tabla no existe, solo se deshace esta consulta
            r = conn.execute(text(f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE estado = 'abierta') AS abiertas, MAX({col_ultima}) AS ultima "
                                  f"FROM {tabla} WHERE {donde}"), par).first()
        return {"corridas": r.n, "abiertas": r.abiertas, "ultima": r.ultima}
    except Exception:
        return {"corridas": None, "abiertas": None, "ultima": None}


def _salida(c: dict, hoy: date, actividad: Optional[dict] = None) -> dict:
    d = {"id": c["id"], "fruta": c["fruta"], "inicio": c["inicio"].isoformat(), "fin": c["fin"].isoformat() if c["fin"] else None}
    if actividad is not None:
        d.update({"estado": estado(c["inicio"], c["fin"], hoy), "etiqueta": etiqueta(c["inicio"], c["fin"]),
                  "corridas": actividad["corridas"], "corridas_abiertas": actividad["abiertas"],
                  "ultima_actividad": actividad["ultima"].isoformat() if actividad["ultima"] else None})
    return d


# ---------------------------------------------------------------------------
# rutas
# ---------------------------------------------------------------------------
class CampanaNueva(BaseModel):
    fruta: str
    inicio: str
    cerrar_actual: bool = False      # relevo: la campaña abierta de la fruta termina el día anterior al inicio de la nueva


class FechaInicio(BaseModel):
    inicio: str


class FechaFin(BaseModel):
    fin: str


def crear_router(engine) -> APIRouter:
    router = APIRouter()

    @router.get("/campanas-datos.js")
    def datos_js():
        """La lista de campañas como script: cada pantalla la carga antes de dibujarse, así no hay que esperar a una consulta aparte.
        Si la base no responde, devuelve `null` y las pantallas usan las campañas que traen de fábrica."""
        try:
            asegurar_tabla(engine)
            with engine.connect() as conn:
                lista = [_salida(c, hoy_peru()) for c in _todas(conn)]
            cuerpo = "window.CAMPANAS_DATOS=" + json.dumps(lista) + ";\n"
        except Exception:
            cuerpo = "window.CAMPANAS_DATOS=null;\n"
        return Response(content=cuerpo, media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @router.get("/api/campanas")
    def listar(actividad: bool = False):
        """Las campañas. Con `actividad=1` añade estado, nombre y actividad (corridas, abiertas, última fecha): es lo que usa el cuadro
        «Gestionar campañas»; sin ella solo trae fruta, inicio y fin (lo justo para refrescar la lista de las pantallas)."""
        asegurar_tabla(engine)
        hoy = hoy_peru()
        with engine.connect() as conn:
            return {"hoy": hoy.isoformat(), "frutas": FRUTAS,
                    "campanas": [_salida(c, hoy, _actividad(conn, c["fruta"], c["inicio"], c["fin"]) if actividad else None) for c in _todas(conn)]}

    @router.post("/api/campanas")
    def abrir(p: CampanaNueva):
        """Abre una campaña. Con una fecha futura queda como «Abre pronto» y empieza sola ese día.
        Con `cerrar_actual`, la campaña que sigue abierta de esa fruta se finaliza el día anterior en la misma operación."""
        asegurar_tabla(engine)
        fruta = (p.fruta or "").strip().lower()
        if fruta not in FRUTAS:
            raise HTTPException(status_code=400, detail="Esa fruta todavía no tiene pantallas en el panel.")
        inicio = leer_fecha(p.inicio, "Fecha de inicio")
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            todas = _todas(conn)
            cerro = None
            abierta = next((c for c in todas if c["fruta"] == fruta and c["fin"] is None), None) if p.cerrar_actual else None
            if abierta:
                ultima = _actividad(conn, fruta, abierta["inicio"], None)["ultima"]
                abierta["fin"] = fin_por_relevo(abierta, ultima, inicio, hoy_peru())
                conn.execute(text("UPDATE campanas SET fin = :f WHERE id = :i"), {"f": abierta["fin"], "i": abierta["id"]})
                cerro = {"id": abierta["id"], "fin": abierta["fin"].isoformat()}
            validar_sin_cruces(todas, fruta, inicio, None)          # si falla, también se deshace el cierre de arriba
            nuevo = conn.execute(text("INSERT INTO campanas (fruta, inicio) VALUES (:f, :i) RETURNING id"), {"f": fruta, "i": inicio}).scalar_one()
        return {"ok": True, "id": nuevo, "cerro": cerro}

    @router.post("/api/campanas/{campana_id}/finalizar")
    def finalizar(campana_id: int, p: FechaFin):
        asegurar_tabla(engine)
        fin = leer_fecha(p.fin, "Fecha de fin")
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            c = _una(conn, campana_id)
            if c["fin"] is not None:
                raise HTTPException(status_code=409, detail="Esa campaña ya está finalizada.")
            if fin < c["inicio"]:
                raise HTTPException(status_code=400, detail=f"La campaña empezó el {fecha_corta(c['inicio'])}: el fin no puede ser antes.")
            ultima = _actividad(conn, c["fruta"], c["inicio"], None)["ultima"]
            if ultima and fin < ultima:                  # las corridas posteriores quedarían fuera de toda campaña
                raise HTTPException(status_code=409, detail=f"Hay corridas hasta el {fecha_corta(ultima)}. Elija esa fecha o una posterior.")
            validar_sin_cruces(_todas(conn), c["fruta"], c["inicio"], fin, ignorar_id=campana_id)
            conn.execute(text("UPDATE campanas SET fin = :f WHERE id = :i"), {"f": fin, "i": campana_id})
        return {"ok": True}

    @router.post("/api/campanas/{campana_id}/reabrir")
    def reabrir(campana_id: int):
        """Deja sin fin una campaña finalizada (por ejemplo, si se cerró por error). Solo si no hay otra posterior que se cruce."""
        asegurar_tabla(engine)
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            c = _una(conn, campana_id)
            if c["fin"] is None:
                raise HTTPException(status_code=409, detail="Esa campaña ya está abierta.")
            validar_sin_cruces(_todas(conn), c["fruta"], c["inicio"], None, ignorar_id=campana_id)
            conn.execute(text("UPDATE campanas SET fin = NULL WHERE id = :i"), {"i": campana_id})
        return {"ok": True}

    @router.post("/api/campanas/{campana_id}/inicio")
    def cambiar_inicio(campana_id: int, p: FechaInicio):
        """Corrige la fecha de inicio de una campaña que todavía no empezó."""
        asegurar_tabla(engine)
        inicio = leer_fecha(p.inicio, "Fecha de inicio")
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DDL})
            c = _una(conn, campana_id)
            if estado(c["inicio"], c["fin"], hoy_peru()) != "proxima":
                raise HTTPException(status_code=409, detail="Solo se puede cambiar la fecha de una campaña que todavía no empezó.")
            validar_sin_cruces(_todas(conn), c["fruta"], inicio, c["fin"], ignorar_id=campana_id)
            conn.execute(text("UPDATE campanas SET inicio = :i WHERE id = :c"), {"i": inicio, "c": campana_id})
        return {"ok": True}

    @router.delete("/api/campanas/{campana_id}")
    def quitar(campana_id: int):
        """Quita una campaña que todavía no empezó (no tiene corridas)."""
        asegurar_tabla(engine)
        with engine.begin() as conn:
            c = _una(conn, campana_id)
            if estado(c["inicio"], c["fin"], hoy_peru()) != "proxima":
                raise HTTPException(status_code=409, detail="Solo se puede quitar una campaña que todavía no empezó. Para cerrarla, finalícela.")
            conn.execute(text("DELETE FROM campanas WHERE id = :i"), {"i": campana_id})
        return {"ok": True}

    return router
