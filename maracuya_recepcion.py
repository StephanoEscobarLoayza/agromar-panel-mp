"""Campaña maracuyá: hoja de recepción (Google Sheets).

La planta lleva los lotes de fruta de maracuyá en una hoja de Google con una pestaña por día de corrida. En cada pestaña:

  * Arriba a la izquierda, la tabla de lotes: LOTE, PROVEEDOR, PROCEDENCIA, FECHA DE INGRESO, BRIX RECEPCIÓN, MALLAS, PALLETS,
    PESO NETO, ESTADO (EN ESPERA, SALDO, FINALIZÓ), UBICACIÓN y Observaciones.
  * A la derecha, los saldos: «LOTES CORRIDA ANT.» (lo que quedó del día anterior) y «LOTES CORRIDA» (lo que queda al terminar).
  * Más abajo, «TIEMPO DE CORRIDA» (hora de inicio y de término) y los lotes procesados.

Aquí solo se leen los lotes y sus saldos; el resto de la hoja no se toca. La hoja debe estar compartida como «cualquier persona con
el enlace puede ver». Se copia a la tabla `my_recepcion` (un espejo: lo que ya no está en la hoja se quita) cada 20 minutos y cuando
se pide desde Sincronizar. Nada de esto toca las tablas de naranja ni las de las corridas.

Además hay una segunda hoja, la de Brix (una fila por lote con BRIX RECEPCIÓN y BRIX PULPEADO, que es el Brix de línea). Se copia a
`my_brix` junto con la anterior y completa los Brix que estén en blanco en los lotes de las corridas; nunca reemplaza uno ya guardado.

Reglas al juntar las pestañas:
  * Los datos fijos de un lote (proveedor, procedencia, fecha, Brix, mallas, pallets y peso) salen de la primera pestaña donde aparece;
    el estado, la ubicación y las observaciones, de la más reciente. Si una pestaña posterior dice otra cosa, se avisa.
  * El saldo de un lote con estado SALDO sale del último bloque de saldos de la hoja; con estado EN ESPERA es todo su peso neto, y
    con estado FINALIZÓ es cero.
"""
import csv
import io
import json
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import text

_DDL = [
    """CREATE TABLE IF NOT EXISTS my_recepcion (
        lote_numero    INTEGER PRIMARY KEY,
        proveedor      TEXT,
        procedencia    TEXT,
        fecha_ingreso  DATE,
        brix_recepcion NUMERIC(7,3),
        mallas         INTEGER,
        pallets        INTEGER,
        peso_neto_kg   NUMERIC(12,2),
        estado         TEXT,
        ubicacion      TEXT,
        observaciones  TEXT,
        saldo_kg       NUMERIC(12,2),
        actualizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS my_recepcion_config (
        id         INTEGER PRIMARY KEY CHECK (id = 1),
        sheet_id   TEXT NOT NULL,
        gid        TEXT,
        ultima     TIMESTAMPTZ,
        resultado  TEXT,
        error      TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS my_brix (
        lote_numero    INTEGER PRIMARY KEY,
        brix_recepcion NUMERIC(7,3),
        brix_linea     NUMERIC(7,3)
    )""",
    """CREATE TABLE IF NOT EXISTS my_brix_config (
        id       INTEGER PRIMARY KEY CHECK (id = 1),
        sheet_id TEXT NOT NULL,
        gid      TEXT
    )""",
]
_listo = False

ESTADOS_EN_PLANTA = ("EN ESPERA", "SALDO", "EN PROCESO")


def asegurar_tablas(engine) -> None:
    """Crea las dos tablas la primera vez que se usan (no hace falta correr ningún script en cada PC)."""
    global _listo
    if _listo:
        return
    with engine.begin() as conn:
        ya = conn.execute(text("SELECT to_regclass('public.my_recepcion') IS NOT NULL AND to_regclass('public.my_recepcion_config') IS NOT NULL "
                               "AND to_regclass('public.my_brix') IS NOT NULL AND to_regclass('public.my_brix_config') IS NOT NULL")).scalar()
        if not ya:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7461003})
            for sentencia in _DDL:
                conn.execute(text(sentencia))
    _listo = True


# ---------------------------------------------------------------------------
# lectura de valores tal como los escribe la hoja
# ---------------------------------------------------------------------------
def numero(s) -> Optional[float]:
    """Lee el número con coma o con punto decimal: «4,859.90» y «4.859,90» → 4859.9; «10,06» y «10.06» → 10.06; «» → None.
    Con los dos signos, el último es el decimal. Con uno solo, es de miles si lo siguen exactamente tres cifras («22.985» → 22985)."""
    s = (s or "").strip().replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        dec, mil = ("," , ".") if s.rfind(",") > s.rfind(".") else (".", ",")
        s = s.replace(mil, "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def brix(s) -> Optional[float]:
    """El Brix nunca pasa de 100: «10,060» o «10.060» es 10.06, no 10060."""
    n = numero(s)
    return n / 1000 if n is not None and n > 100 else n


def entero(s) -> Optional[int]:
    n = numero(s)
    return int(round(n)) if n is not None else None


def fecha(s) -> Optional[date]:
    """«11/12/2026» o «16/12/26» (día/mes/año) → date; lo demás → None."""
    s = ((s or "").strip().split(" ") or [""])[0]               # «14/12/2026 08:00» → solo el día
    for formato in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, formato).date()
        except ValueError:
            pass
    return None


def _celda(fila, i) -> str:
    return fila[i].strip() if i < len(fila) and fila[i] is not None else ""


# ---------------------------------------------------------------------------
# una pestaña
# ---------------------------------------------------------------------------
def leer_pestana(filas) -> dict:
    """Lotes, saldos y fecha de una pestaña (filas = lo que devuelve csv.reader). Sin tabla de lotes devuelve lotes = []."""
    ini = next((i for i, f in enumerate(filas) if _celda(f, 0).upper() == "LOTE" and _celda(f, 1).upper().startswith("PROVEEDOR")), None)
    out = {"lotes": [], "saldo_anterior": {}, "saldo_final": {}, "fecha": None, "hoja_anterior": None}

    for f in filas:                                              # fechas de la hoja
        if _celda(f, 1).upper().startswith("HORA INICIO") and out["fecha"] is None:
            out["fecha"] = fecha(_celda(f, 3)) or out["fecha"]
        for j, c in enumerate(f):
            if c.strip().lower().startswith("hoja anterior"):
                out["hoja_anterior"] = fecha(_celda(f, j + 1)) or out["hoja_anterior"]
    if out["fecha"] is None and out["hoja_anterior"] is not None:
        out["fecha"] = out["hoja_anterior"] + timedelta(days=1)

    for f in filas:                                              # bloques de saldo (a la derecha)
        for bloque, col in (("saldo_anterior", 13), ("saldo_final", 18)):
            lote = _celda(f, col)
            kg = numero(_celda(f, col + 3))
            if lote.isdigit() and kg is not None:
                out[bloque][int(lote)] = kg

    if ini is None:
        return out
    for f in filas[ini + 1:]:
        if _celda(f, 1).upper().startswith("TIEMPO DE CORRIDA"):
            break
        lote = _celda(f, 0)
        if not lote.isdigit():
            continue
        out["lotes"].append({
            "lote_numero": int(lote), "proveedor": _celda(f, 1) or None, "procedencia": _celda(f, 2) or None,
            "fecha_ingreso": fecha(_celda(f, 3)), "brix_recepcion": brix(_celda(f, 4)), "mallas": entero(_celda(f, 5)),
            "pallets": entero(_celda(f, 6)), "peso_neto_kg": numero(_celda(f, 7)),
            "estado": _celda(f, 8).upper() or None, "ubicacion": _celda(f, 9) or None, "observaciones": _celda(f, 10) or None,
        })
    return out


# ---------------------------------------------------------------------------
# varias pestañas → un lote por número
# ---------------------------------------------------------------------------
_FIJOS = ("proveedor", "procedencia", "fecha_ingreso", "brix_recepcion", "mallas", "pallets", "peso_neto_kg")
_ROTULO = {"proveedor": "el proveedor", "procedencia": "la procedencia", "fecha_ingreso": "la fecha de ingreso",
           "brix_recepcion": "el Brix", "mallas": "las mallas", "pallets": "los pallets", "peso_neto_kg": "el peso neto"}


def juntar(pestanas) -> dict:
    """pestanas: lista de `leer_pestana` en cualquier orden. Devuelve {"lotes": [...], "avisos": [...]}."""
    orden = sorted(enumerate(pestanas), key=lambda p: (p[1]["fecha"] or date.min, p[0]))
    pestanas = [p for _, p in orden]
    lotes: dict = {}
    avisos: list = []
    for p in pestanas:
        for l in p["lotes"]:
            n = l["lote_numero"]
            if n not in lotes:
                lotes[n] = dict(l)
                continue
            x = lotes[n]
            for k in ("estado", "ubicacion", "observaciones"):            # lo que cambia día a día: manda la hoja más reciente
                x[k] = l[k]
            for k in _FIJOS:                                              # lo fijo: manda la primera; si hay otra cosa, se avisa
                if x[k] is None and l[k] is not None:
                    x[k] = l[k]
                elif l[k] is not None and x[k] is not None and l[k] != x[k]:
                    cuando = p["fecha"].strftime("%d/%m") if p["fecha"] else "otra pestaña"
                    avisos.append(f"Lote {n}: {_ROTULO[k]} no coincide entre pestañas (se usa «{_mostrar(x[k])}», en la hoja del {cuando} dice «{_mostrar(l[k])}»).")
    # saldos: el último bloque que trae la hoja (el «anterior» de una pestaña vale como el «final» de la anterior)
    ultimo, saldo = date.min, {}
    for p in pestanas:
        for bloque, desfase in (("saldo_final", 0), ("saldo_anterior", -1)):
            if p[bloque] and p["fecha"] is not None and p["fecha"] + timedelta(days=desfase) >= ultimo:
                ultimo, saldo = p["fecha"] + timedelta(days=desfase), p[bloque]
    for n, x in lotes.items():
        e = x["estado"] or ""
        if e.startswith("FINALIZ"):
            x["saldo_kg"] = 0.0
        elif e == "EN ESPERA":
            x["saldo_kg"] = x["peso_neto_kg"]
        else:
            x["saldo_kg"] = saldo.get(n)
        if e == "SALDO" and n not in saldo:
            avisos.append(f"Lote {n}: figura con saldo pero la hoja no indica cuántos kg quedan.")
    return {"lotes": sorted(lotes.values(), key=lambda l: l["lote_numero"]), "avisos": avisos}


def _mostrar(v) -> str:
    if isinstance(v, date):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


# ---------------------------------------------------------------------------
# descarga
# ---------------------------------------------------------------------------
def leer_enlace(enlace: str):
    """Del enlace de Google Sheets saca (id de la hoja, id de la pestaña o None)."""
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", enlace or "")
    if not m:
        raise HTTPException(status_code=400, detail="Ese no parece un enlace de Google Sheets. Copie la dirección completa de la hoja, que empieza con docs.google.com/spreadsheets.")
    g = re.search(r"[#?&]gid=(\d+)", enlace)
    return m.group(1), (g.group(1) if g else None)


def _bajar(url: str) -> str:
    peticion = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(peticion, timeout=30) as r:
        tipo = r.headers.get("Content-Type", "")
        cuerpo = r.read().decode("utf-8", "ignore")
    return cuerpo if "text/html" not in tipo else ""


def _gids(sheet_id: str, gid_hint: Optional[str]) -> list:
    """Las pestañas visibles de la hoja (en el orden de la página). Si no se pueden listar, solo la del enlace."""
    gids = []
    try:
        pagina = urllib.request.urlopen(urllib.request.Request(f"https://docs.google.com/spreadsheets/d/{sheet_id}/htmlview", headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read().decode("utf-8", "ignore")
        gids = list(dict.fromkeys(re.findall(r"gid=(\d+)", pagina)))
    except Exception:
        pass
    if gid_hint and gid_hint not in gids:
        gids.append(gid_hint)
    return gids or ["0"]


def descargar_pestanas(sheet_id: str, gid_hint: Optional[str]) -> list:
    pestanas = []
    for gid in _gids(sheet_id, gid_hint):
        try:
            cuerpo = _bajar(f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise HTTPException(status_code=400, detail="El panel no puede leer esa hoja. En Google Sheets use «Compartir» y deje «Cualquier persona con el enlace» como lector.")
            if e.code == 404:
                raise HTTPException(status_code=400, detail="No se encontró esa hoja. Revise que el enlace esté completo.")
            raise HTTPException(status_code=502, detail="Google no respondió. Intente de nuevo en unos minutos.")
        if cuerpo:
            pestanas.append(leer_pestana(list(csv.reader(io.StringIO(cuerpo)))))
    if not pestanas:
        raise HTTPException(status_code=400, detail="El panel no puede leer esa hoja. En Google Sheets use «Compartir» y deje «Cualquier persona con el enlace» como lector.")
    return pestanas


# ---------------------------------------------------------------------------
# hoja de Brix
# ---------------------------------------------------------------------------
def leer_brix(filas) -> dict:
    """{lote: (Brix de recepción, Brix de línea)} de la hoja de Brix. Las columnas se buscan por su título; «BRIX PULPEADO» es el de línea."""
    for i, f in enumerate(filas):
        titulos = [c.strip().upper() for c in f]
        linea = next((j for j, t in enumerate(titulos) if "PULPEADO" in t and "BRIX" in t), None)
        lote = next((j for j, t in enumerate(titulos) if t.startswith("LOTE")), None)
        if linea is None or lote is None:
            continue
        rec = next((j for j, t in enumerate(titulos) if "BRIX" in t and "RECEP" in t), None)
        salida = {}
        for r in filas[i + 1:]:
            n = _celda(r, lote)
            if n.isdigit():
                salida[int(n)] = (brix(_celda(r, rec)) if rec is not None else None, brix(_celda(r, linea)))
        return salida
    return {}


def guardar_enlace_brix(engine, enlace: str) -> Optional[dict]:
    asegurar_tablas(engine)
    sheet_id, gid = leer_enlace(enlace)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO my_brix_config (id, sheet_id, gid) VALUES (1, :s, :g) ON CONFLICT (id) DO UPDATE SET sheet_id = EXCLUDED.sheet_id, gid = EXCLUDED.gid"),
                     {"s": sheet_id, "g": gid})
    return sincronizar_brix(engine)


def sincronizar_brix(engine) -> Optional[dict]:
    """Copia la hoja de Brix y completa los Brix en blanco de los lotes de las corridas. None si no hay hoja conectada."""
    with engine.connect() as conn:
        cfg = conn.execute(text("SELECT sheet_id, gid FROM my_brix_config WHERE id = 1")).first()
    if cfg is None:
        return None
    cuerpo = _bajar(f"https://docs.google.com/spreadsheets/d/{cfg.sheet_id}/export?format=csv&gid={cfg.gid or '0'}")
    datos = leer_brix(list(csv.reader(io.StringIO(cuerpo))))
    if not datos:
        return {"lotes": 0, "completados": 0}
    with engine.begin() as conn:
        for n, (rec, linea) in datos.items():
            conn.execute(text("INSERT INTO my_brix (lote_numero, brix_recepcion, brix_linea) VALUES (:n, :r, :l) "
                              "ON CONFLICT (lote_numero) DO UPDATE SET brix_recepcion = EXCLUDED.brix_recepcion, brix_linea = EXCLUDED.brix_linea"),
                         {"n": n, "r": rec, "l": linea})
        completados = sum(conn.execute(text(f"UPDATE my_corrida_lotes l SET {c} = b.{c} FROM my_brix b "
                                            f"WHERE l.lote_numero = b.lote_numero AND l.{c} IS NULL AND b.{c} IS NOT NULL")).rowcount
                          for c in ("brix_linea", "brix_recepcion"))
    return {"lotes": len(datos), "completados": completados}


def brix_de(conn, numero: int) -> tuple:
    """(Brix de recepción, Brix de línea) del lote según la hoja de Brix; (None, None) si no figura."""
    if not conn.execute(text("SELECT to_regclass('public.my_brix') IS NOT NULL")).scalar():
        return None, None
    f = conn.execute(text("SELECT brix_recepcion, brix_linea FROM my_brix WHERE lote_numero = :n"), {"n": numero}).first()
    return (None, None) if f is None else tuple(float(v) if v is not None else None for v in f)


# ---------------------------------------------------------------------------
# base de datos
# ---------------------------------------------------------------------------
def config(conn) -> Optional[dict]:
    f = conn.execute(text("SELECT sheet_id, gid, ultima, resultado, error FROM my_recepcion_config WHERE id = 1")).first()
    return None if f is None else dict(f._mapping)


def guardar_enlace(engine, enlace: str) -> dict:
    sheet_id, gid = leer_enlace(enlace)
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO my_recepcion_config (id, sheet_id, gid) VALUES (1, :s, :g)
            ON CONFLICT (id) DO UPDATE SET sheet_id = EXCLUDED.sheet_id, gid = EXCLUDED.gid, ultima = NULL, resultado = NULL, error = NULL
        """), {"s": sheet_id, "g": gid})
    return sincronizar(engine, ya_validado=False)


def quitar_enlace(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM my_recepcion_config WHERE id = 1"))
        conn.execute(text("DELETE FROM my_recepcion"))


def sincronizar(engine, ya_validado: bool = True) -> dict:
    """Descarga la hoja y deja `my_recepcion` igual a ella. Todo o nada. Devuelve los conteos y los avisos."""
    asegurar_tablas(engine)
    with engine.connect() as conn:
        cfg = config(conn)
    if cfg is None:
        raise HTTPException(status_code=400, detail="Todavía no hay una hoja de recepción conectada.")
    try:
        pestanas = descargar_pestanas(cfg["sheet_id"], cfg["gid"])
        junto = juntar(pestanas)
        if not junto["lotes"]:
            raise HTTPException(status_code=400, detail="No se encontró la tabla de lotes en esa hoja (debe empezar con las columnas LOTE, PROVEEDOR, PROCEDENCIA…).")
    except HTTPException as e:
        _anotar(engine, None, str(e.detail))
        raise
    except Exception:
        _anotar(engine, None, "No se pudo leer la hoja de recepción.")
        raise HTTPException(status_code=502, detail="No se pudo leer la hoja de recepción. Intente de nuevo en unos minutos.")
    with engine.begin() as conn:
        antes = {f.lote_numero for f in conn.execute(text("SELECT lote_numero FROM my_recepcion"))}
        for l in junto["lotes"]:
            conn.execute(text("""
                INSERT INTO my_recepcion (lote_numero, proveedor, procedencia, fecha_ingreso, brix_recepcion, mallas, pallets, peso_neto_kg,
                                          estado, ubicacion, observaciones, saldo_kg, actualizado_en)
                VALUES (:lote_numero, :proveedor, :procedencia, :fecha_ingreso, :brix_recepcion, :mallas, :pallets, :peso_neto_kg,
                        :estado, :ubicacion, :observaciones, :saldo_kg, now())
                ON CONFLICT (lote_numero) DO UPDATE SET proveedor = EXCLUDED.proveedor, procedencia = EXCLUDED.procedencia,
                    fecha_ingreso = EXCLUDED.fecha_ingreso, brix_recepcion = EXCLUDED.brix_recepcion, mallas = EXCLUDED.mallas,
                    pallets = EXCLUDED.pallets, peso_neto_kg = EXCLUDED.peso_neto_kg, estado = EXCLUDED.estado,
                    ubicacion = EXCLUDED.ubicacion, observaciones = EXCLUDED.observaciones, saldo_kg = EXCLUDED.saldo_kg, actualizado_en = now()
            """), l)
        vigentes = [l["lote_numero"] for l in junto["lotes"]]
        quitados = conn.execute(text("DELETE FROM my_recepcion WHERE NOT (lote_numero = ANY(:v))"), {"v": vigentes}).rowcount
    resultado = {"lotes": len(junto["lotes"]), "nuevos": len([n for n in vigentes if n not in antes]), "quitados": quitados,
                 "pestanas": len(pestanas), "avisos": junto["avisos"][:20]}
    try:
        resultado["brix"] = sincronizar_brix(engine)
    except Exception:                                   # la hoja de Brix es un extra: no debe tumbar la de recepción
        resultado["brix"] = None
    _anotar(engine, resultado, None)
    return resultado


def _anotar(engine, resultado: Optional[dict], error: Optional[str]) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE my_recepcion_config SET ultima = now(), resultado = :r, error = :e WHERE id = 1"),
                         {"r": json.dumps(resultado, ensure_ascii=False) if resultado else None, "e": error})
    except Exception:
        pass


def sincronizar_si_hay(engine) -> Optional[dict]:
    """Para el sincronizador automático: no hace nada si no hay hoja conectada; los errores quedan anotados, no se propagan."""
    asegurar_tablas(engine)
    with engine.connect() as conn:
        if config(conn) is None:
            return None
    try:
        return sincronizar(engine)
    except HTTPException:
        return None


def estado(conn) -> dict:
    cfg = config(conn)
    if cfg is None:
        return {"conectada": False}
    r = conn.execute(text("""
        SELECT COUNT(*) AS lotes,
               COUNT(*) FILTER (WHERE estado = ANY(:e)) AS en_planta,
               COALESCE(SUM(saldo_kg) FILTER (WHERE estado = ANY(:e)), 0) AS saldo_kg,
               MAX(fecha_ingreso) AS ultimo_ingreso
        FROM my_recepcion
    """), {"e": list(ESTADOS_EN_PLANTA)}).first()
    return {
        "conectada": True, "ultima": cfg["ultima"].isoformat() if cfg["ultima"] else None, "error": cfg["error"],
        "resultado": json.loads(cfg["resultado"]) if cfg["resultado"] else None,
        "lotes": r.lotes, "en_planta": r.en_planta, "saldo_kg": float(r.saldo_kg or 0),
        "ultimo_ingreso": r.ultimo_ingreso.isoformat() if r.ultimo_ingreso else None,
    }


def lotes(conn) -> list:
    """Los lotes de la hoja, como diccionarios sencillos (fechas en texto, números en float)."""
    salida = []
    for f in conn.execute(text("""
        SELECT lote_numero, proveedor, procedencia, fecha_ingreso, brix_recepcion, mallas, pallets, peso_neto_kg, estado, ubicacion, observaciones, saldo_kg
        FROM my_recepcion ORDER BY lote_numero DESC
    """)):
        d = dict(f._mapping)
        d["fecha_ingreso"] = d["fecha_ingreso"].isoformat() if d["fecha_ingreso"] else None
        for k in ("brix_recepcion", "peso_neto_kg", "saldo_kg"):
            d[k] = float(d[k]) if d[k] is not None else None
        salida.append(d)
    return salida


def ficha(conn, numero: int) -> Optional[dict]:
    f = conn.execute(text("""
        SELECT lote_numero, proveedor, procedencia, fecha_ingreso, brix_recepcion, mallas, pallets, peso_neto_kg, estado, ubicacion, saldo_kg
        FROM my_recepcion WHERE lote_numero = :n
    """), {"n": numero}).first()
    if f is None:
        return None
    d = dict(f._mapping)
    d["fecha_ingreso"] = d["fecha_ingreso"].isoformat() if d["fecha_ingreso"] else None
    for k in ("brix_recepcion", "peso_neto_kg", "saldo_kg"):
        d[k] = float(d[k]) if d[k] is not None else None
    return d
