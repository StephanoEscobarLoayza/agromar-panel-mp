"""Carga las hojas del Excel de producción de maracuyá («Trazabilidad My 2026.xlsx») en las tablas my_* del panel.

Una hoja = una corrida. Se puede volver a correr cuando producción agregue hojas nuevas: las que ya están cargadas se
saltan (a menos que se pida --actualizar, que refresca sus datos sin perder los despachos ya registrados).

    python importar_maracuya.py "C:\\ruta\\Trazabilidad My 2026.xlsx" --simular     # solo lee y muestra, no escribe nada
    python importar_maracuya.py "C:\\ruta\\Trazabilidad My 2026.xlsx"               # carga las hojas nuevas
    python importar_maracuya.py "C:\\ruta\\Trazabilidad My 2026.xlsx" --actualizar  # además refresca las ya cargadas
"""
import argparse
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from dotenv import load_dotenv
from sqlalchemy import text

import maracuya

MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
         "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}
TIPOS = ("jcc", "jsc", "jsa")


def num(v):
    """Número de una celda; el Excel trae algunos como texto («2000», «0») o con espacios."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def entero(v):
    n = num(v)
    return int(round(n)) if n is not None else None


def texto(v):
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def a_fecha(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        try:
            return date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None
    return None


def clave(etiqueta) -> str:
    return re.sub(r"\s+", " ", str(etiqueta or "")).strip().lower()


def clave_hoja(nombre) -> str:
    """Para reconocer la misma corrida aunque la hoja venga escrita distinto: sin mayúsculas, espacios de más, ceros delante del
    día ni el año al final."""
    n = re.sub(r"\s*-\s*", "-", clave(nombre))
    return re.sub(r"\s+20\d\d$", "", re.sub(r"^0+(?=\d)", "", n))


def datos_del_nombre(nombre: str, referencia: date = None):
    """«05.1-mayo-jcc my» -> (fecha, 'JCC', variante). None si no se entiende el nombre. El nombre no trae el año: es el más
    reciente que no pase de `referencia` (cuándo llegó la fruta de la hoja; si no se sabe, hoy) en más de 45 días."""
    n = nombre.lower()
    m = re.match(r"\s*(\d{1,2})(?:\.\d+)?\s*-\s*([a-záéíóú]+)", n)
    t = re.search(r"\b(jcc|jsc|jsa)\b", n)
    if not m or not t or m.group(2) not in MESES:
        return None
    referencia = referencia or date.today()
    fecha = None
    for anio in (referencia.year + 1, referencia.year, referencia.year - 1):
        try:
            posible = date(anio, MESES[m.group(2)], int(m.group(1)))
        except ValueError:
            continue
        if posible <= referencia + timedelta(days=45):
            fecha = posible
            break
    if fecha is None:
        return None
    variante = "ORG NP" if ("org" in n or re.search(r"\bnp\b", n)) else None
    return fecha, t.group(1).upper(), variante


def leer_hoja(ws):
    """Devuelve (corrida, avisos) o (None, [motivo]) si la hoja no es una corrida."""
    nombre = re.sub(r"\s+", " ", ws.title).strip()
    if datos_del_nombre(nombre) is None:
        return None, [f"«{nombre}»: no parece una hoja de corrida (se omite)."]
    avisos = []
    hdr = next((r for r in range(1, 15) if clave(ws.cell(r, 2).value) == "proceso"), None)
    if hdr is None:
        return None, [f"«{nombre}»: no se encontró la fila de encabezados (se omite)."]
    lotes, r = [], hdr + 1
    while r <= min(ws.max_row, hdr + 80):
        lote = ws.cell(r, 3).value
        if lote is None or texto(lote) is None:
            break
        n_lote = entero(lote)
        if n_lote is None:
            avisos.append(f"«{nombre}» fila {r}: lote «{lote}» no es un número (se omite la fila).")
            r += 1
            continue
        lotes.append({
            "orden": len(lotes) + 1, "lote_numero": n_lote, "grp": texto(ws.cell(r, 4).value),
            "fecha_ingreso": a_fecha(ws.cell(r, 5).value), "procedencia": (texto(ws.cell(r, 7).value) or "").upper() or None,
            "distrito": (texto(ws.cell(r, 8).value) or "").upper() or None, "proveedor": texto(ws.cell(r, 9).value),
            "peso_neto_kg": num(ws.cell(r, 10).value), "mallas": entero(ws.cell(r, 11).value),
            "peso_con_dscto_kg": num(ws.cell(r, 13).value), "brix_recepcion": num(ws.cell(r, 14).value),
            "brix_linea": num(ws.cell(r, 15).value), "pct_dscto": num(ws.cell(r, 16).value),
            "kg_dscto": num(ws.cell(r, 17).value), "precio": num(ws.cell(r, 19).value),
        })
        r += 1
    if not lotes:
        return None, [f"«{nombre}»: no tiene lotes (se omite)."]
    llegadas = sorted(l["fecha_ingreso"] for l in lotes if l["fecha_ingreso"])          # la del medio: un año mal digitado no arrastra
    fecha, tipo, variante = datos_del_nombre(nombre, llegadas[len(llegadas) // 2] if llegadas else a_fecha(ws.cell(2, 4).value))
    res = {}
    for rr in range(r, min(ws.max_row, r + 60) + 1):
        et = clave(ws.cell(rr, 2).value)
        if et and et not in res:
            res[et] = (ws.cell(rr, 6).value, ws.cell(rr, 7).value)
    g = lambda k: num(res.get(k, (None, None))[1])          # noqa: E731 - valor de la columna G
    f = lambda k: num(res.get(k, (None, None))[0])          # noqa: E731 - valor de la columna F
    tambores = entero(res.get("tambores und", (None, None))[1])
    corrida = {
        "hoja": nombre, "fecha": fecha, "tipo_proceso": tipo, "variante": variante,
        "mp_kg": g("mp kg"), "horas_pulpeado": g("hr pulpeado"), "volumen_litros": g("volumen litros"),
        "tambores": tambores, "peso_tambor_kg": g("peso neto del tambor kg"), "pt_kg": g("pt kg"),
        "rendimiento": g("rendimiento"), "brix_tk": g("brix promedio tk"), "densidad": g("densidad aparante kg/l"),
        "masa_jugo_kg": g("masa del jugo simple kg"), "semilla_kg": f("semilla"), "cascara_kg": f("cascara"),
        "lotes": lotes,
    }
    if not tambores:
        avisos.append(f"«{nombre}»: la hoja no indica cuántos tambores salieron (no se crean tambores).")
    elif tambores > 999:
        avisos.append(f"«{nombre}»: {tambores} tambores es una cantidad dudosa (no se crean tambores).")
        corrida["tambores_sin_crear"] = True
    if corrida["mp_kg"] is None:
        avisos.append(f"«{nombre}»: la hoja no trae la materia prima del resumen.")
    return corrida, avisos


def leer_libro(ruta: str):
    wb = openpyxl.load_workbook(ruta, data_only=True)
    corridas, avisos = [], []
    for ws in wb.worksheets:
        c, av = leer_hoja(ws)
        avisos.extend(av)
        if c:
            corridas.append(c)
    # un mismo día y tipo con varias hojas (p. ej. «05» y «05.1»): el código lleva -2, -3… según el orden del libro
    vistos = Counter()
    for c in corridas:
        k = (c["fecha"], c["tipo_proceso"])
        vistos[k] += 1
        c["repetido"] = vistos[k]
        c["codigo_lote_pt"] = maracuya.codigo_lote_pt(c["fecha"], c["tipo_proceso"], vistos[k])
    return corridas, avisos


_COLS_CORRIDA = ["hoja", "fecha", "tipo_proceso", "variante", "codigo_lote_pt", "mp_kg", "horas_pulpeado", "volumen_litros",
                 "tambores", "peso_tambor_kg", "pt_kg", "rendimiento", "brix_tk", "densidad", "masa_jugo_kg", "semilla_kg", "cascara_kg"]
_COLS_LOTE = ["orden", "lote_numero", "grp", "fecha_ingreso", "procedencia", "distrito", "proveedor", "peso_neto_kg", "mallas",
              "peso_con_dscto_kg", "brix_recepcion", "brix_linea", "pct_dscto", "kg_dscto", "precio"]


def _insertar_lotes(conn, corrida_id: int, lotes):
    params, valores = {"c": corrida_id}, []
    for i, lo in enumerate(lotes):
        marcas = []
        for col in _COLS_LOTE:
            p = f"{col}_{i}"
            params[p] = lo[col]
            marcas.append(f":{p}")
        valores.append("(:c, " + ", ".join(marcas) + ")")
    conn.execute(text(f"INSERT INTO my_corrida_lotes (corrida_id, {', '.join(_COLS_LOTE)}) VALUES " + ", ".join(valores)), params)


def _crear_tambores(conn, corrida_id: int, codigo: str, desde: int, hasta: int):
    if hasta < desde:
        return
    conn.execute(text("""
        INSERT INTO my_tambores (corrida_id, numero, codigo)
        SELECT :c, n, :cod || '-' || lpad(CAST(n AS text), 3, '0') FROM generate_series(CAST(:a AS integer), CAST(:b AS integer)) AS n
    """), {"c": corrida_id, "cod": codigo, "a": desde, "b": hasta})


def cargar(conn, corridas, actualizar: bool):
    nuevas, actualizadas, saltadas, avisos = 0, 0, 0, []
    existentes, del_dia, nombres, codigos_usados = {}, {}, set(), set()
    for r in conn.execute(text("SELECT id, hoja, fecha, tipo_proceso, codigo_lote_pt, tambores FROM my_corridas")):
        existentes[(clave_hoja(r.hoja), r.fecha.year)] = r
        del_dia.setdefault((r.fecha, r.tipo_proceso), []).append(r.hoja)
        nombres.add(r.hoja)
        codigos_usados.add(r.codigo_lote_pt)
    for c in corridas:
        ya = existentes.get((clave_hoja(c["hoja"]), c["fecha"].year))
        if ya is None:
            c["nueva"] = True
            otras = del_dia.get((c["fecha"], c["tipo_proceso"]))
            if otras:                              # mismo día y tipo con otro nombre: que la persona mire antes de cargar
                avisos.append(f"«{c['hoja']}»: ya hay una corrida {c['tipo_proceso']} del {c['fecha']:%d/%m/%Y} («{'», «'.join(otras)}»). "
                              "Revise que no sea la misma antes de cargar.")
            if c["hoja"] in nombres:               # la de otro año con el mismo nombre
                c["hoja"] = f"{c['hoja']} {c['fecha'].year}"
            # el código de lote no se reutiliza: si por casualidad ya existe (otra hoja del mismo día), se sigue numerando
            k = c["repetido"]
            while c["codigo_lote_pt"] in codigos_usados:
                k += 1
                c["codigo_lote_pt"] = maracuya.codigo_lote_pt(c["fecha"], c["tipo_proceso"], k)
            codigos_usados.add(c["codigo_lote_pt"])
            cid = conn.execute(text(
                f"INSERT INTO my_corridas ({', '.join(_COLS_CORRIDA)}) VALUES ({', '.join(':' + k for k in _COLS_CORRIDA)}) RETURNING id"),
                {k: c[k] for k in _COLS_CORRIDA}).scalar_one()
            _insertar_lotes(conn, cid, c["lotes"])
            if c["tambores"] and not c.get("tambores_sin_crear"):
                _crear_tambores(conn, cid, c["codigo_lote_pt"], 1, c["tambores"])
            nuevas += 1
        elif not actualizar:
            saltadas += 1
        else:
            cid = ya.id
            # una casilla vacía en el Excel no borra lo que ya está anotado en la página
            campos = [k for k in _COLS_CORRIDA if k not in ("hoja", "codigo_lote_pt") and c[k] is not None]
            conn.execute(text(f"UPDATE my_corridas SET {', '.join(f'{k} = :{k}' for k in campos)} WHERE id = :id"),
                         {**{k: c[k] for k in campos}, "id": cid})
            conn.execute(text("DELETE FROM my_corrida_lotes WHERE corrida_id = :c"), {"c": cid})
            _insertar_lotes(conn, cid, c["lotes"])
            n_ahora = conn.execute(text("SELECT COALESCE(MAX(numero), 0) FROM my_tambores WHERE corrida_id = :c"), {"c": cid}).scalar_one()
            n_hoja = 0 if c.get("tambores_sin_crear") else (c["tambores"] or 0)
            if c["tambores"] is None:
                pass                               # la hoja no dice cuántos salieron: se quedan los que había
            elif n_hoja > n_ahora:
                _crear_tambores(conn, cid, ya.codigo_lote_pt, n_ahora + 1, n_hoja)
            elif n_hoja < n_ahora:
                borrados = len(conn.execute(text(
                    "DELETE FROM my_tambores WHERE corrida_id = :c AND numero > :n AND despacho_id IS NULL RETURNING numero"), {"c": cid, "n": n_hoja}).fetchall())
                if borrados < n_ahora - n_hoja:
                    avisos.append(f"«{c['hoja']}»: la hoja ahora indica {n_hoja} tambores pero hay despachos sobre los {n_ahora} anteriores; se conservaron esos tambores.")
            actualizadas += 1
    return nuevas, actualizadas, saltadas, avisos


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("excel")
    ap.add_argument("--simular", action="store_true", help="solo leer el Excel y mostrar el resumen")
    ap.add_argument("--actualizar", action="store_true", help="refrescar también las hojas que ya estaban cargadas")
    a = ap.parse_args()
    if not Path(a.excel).is_file():
        sys.exit(f"No se encuentra el archivo: {a.excel}")

    corridas, avisos = leer_libro(a.excel)
    lotes = sum(len(c["lotes"]) for c in corridas)
    tambores = sum(c["tambores"] or 0 for c in corridas if not c.get("tambores_sin_crear"))
    print(f"Hojas de corrida leídas: {len(corridas)}  ·  filas de lotes: {lotes}  ·  tambores: {tambores}")
    tipos = Counter(c["tipo_proceso"] for c in corridas)
    print("Por tipo: " + ", ".join(f"{k} {v}" for k, v in sorted(tipos.items())))
    for av in avisos:
        print("AVISO:", av)
    cods = [c["codigo_lote_pt"] for c in corridas]
    if len(set(cods)) != len(cods):
        sys.exit("Hay códigos de lote repetidos; no se continúa.")
    print(f"Primer lote de PT: {cods[0]}  ·  último: {cods[-1]}")
    if a.simular:
        print("Simulación: no se escribió nada en la base de datos.")
        return

    from db import crear_motor
    load_dotenv(Path(__file__).parent / ".env")
    url = os.environ.get("DATABASE_URL_POOLED") or os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Falta DATABASE_URL en .env")
    engine = crear_motor(url, pool_pre_ping=True)
    maracuya.asegurar_tablas(engine)
    with engine.begin() as conn:                       # todo o nada: si algo falla no queda una carga a medias
        nuevas, actualizadas, saltadas, av2 = cargar(conn, corridas, a.actualizar)
    for av in av2:
        print("AVISO:", av)
    print(f"Listo. Corridas nuevas: {nuevas}  ·  actualizadas: {actualizadas}  ·  ya cargadas (sin cambios): {saltadas}")


if __name__ == "__main__":
    main()
