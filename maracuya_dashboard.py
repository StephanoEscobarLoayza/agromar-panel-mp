"""Datos ya agregados para el Dashboards de la campaña maracuyá.

Mismas reglas y misma forma que `dashboard.py` (naranja), para que la pantalla se vea y se lea igual:

  * MP procesada de una corrida = la materia prima de su hoja de producción (si no la trae, la suma de sus lotes).
  * Rendimiento de una corrida = el de su hoja (producto terminado ÷ MP). Por tipo y en el total se pondera por MP
    (Σ rendimiento × MP ÷ Σ MP): nunca se promedian porcentajes sueltos.
  * La comparación del rendimiento de cada tipo es contra su ÚLTIMA corrida anterior al período, no contra el período anterior.

Aquí no hay acceso a la base: son funciones puras sobre las filas que les pasa maracuya.py, para poder probarlas.
"""
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta

from dashboard import _bloques, _inicio_bloque, _min_parada, _serie, _siguiente_bloque, _top, granularidad, minutos_de_planta, ventana_anterior      # los períodos, las series y las paradas se calculan igual que en naranja

TIPOS = ["JSA", "JCC", "JSC"]
OTRO = "Otro"


def _f(v):
    return float(v) if v is not None else None


def _dia(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.fromisoformat(str(v)[:10]).date()


def clave_nombre(nombre) -> str:
    """Clave para reconocer el mismo nombre escrito distinto en las hojas: sin mayúsculas, tildes, puntos ni comas, y con las
    siglas unificadas («S.A.C.», «S.A.C» y «SAC» son lo mismo). Solo sirve para agrupar: lo que se muestra es la escritura más usada."""
    t = unicodedata.normalize("NFKD", str(nombre or "").upper())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = re.sub(r"[.,;]", " ", t)
    for sigla in ("SAC", "SRL", "EIRL", "SA"):
        t = re.sub(r"\b" + r"\s*".join(sigla) + r"\b", sigla, t)
    return re.sub(r"\s+", " ", t).strip()


_MESES_NOMBRE = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]        # abreviados, como se escriben en la planta


def nombre_de_codigo(codigo, defecto=None, manual=None) -> str:
    """El nombre con que se muestra una corrida, con el mes abreviado y guiones, a partir de su código de lote de producto
    terminado: MY-260710-JCC -> «10-Jul-JCC»; si ese día hubo otra del mismo tipo, MY-260710-JCC-2 -> «10-Jul-JCC (2)».
    Si el código no tiene esa forma se devuelve `defecto` (o, sin él, el código tal cual). Si la corrida tiene un nombre
    escrito a mano (`manual`), ese manda."""
    if manual and str(manual).strip():
        return str(manual).strip()
    m = re.fullmatch(r"MY-(\d{2})(\d{2})(\d{2})-(.+?)(?:-(\d+))?", str(codigo or "").strip().upper())
    if not m or not 1 <= int(m.group(2)) <= 12:
        return defecto if defecto is not None else str(codigo or "")
    _, mes, dia, tipo, k = m.groups()
    return f"{dia}-{_MESES_NOMBRE[int(mes) - 1]}-{tipo}" + (f" ({k})" if k else "")


def tipo_de(c) -> str:
    t = (c.get("tipo_proceso") or "").strip().upper()
    return t if t in TIPOS else OTRO


def fmt_kg(n) -> str:
    return f"{round(float(n)):,}" if n is not None else "—"


def avisos_corrida(c) -> list:
    """Diferencias de una hoja que conviene revisar. No se corrigen: se muestran tal como vienen.

    `c` trae el resumen de la corrida y, ya sumados, los datos de sus lotes: n_lotes, suma_lotes_kg, sin_proveedor,
    sin_procedencia, sin_brix, sin_kg."""
    avisos = []
    pendientes = c.get("sin_kg") or 0
    if pendientes:
        avisos.append(f"{pendientes} {'lote' if pendientes == 1 else 'lotes'} con peso pendiente.")
    suma, mp = _f(c.get("suma_lotes_kg")), _f(c.get("mp_kg"))
    if c.get("n_lotes") and mp is not None and suma is not None and abs(suma - mp) > 1:
        avisos.append(f"La suma de los lotes de la hoja ({fmt_kg(suma)} kg) no coincide con la materia prima de su resumen ({fmt_kg(mp)} kg).")
    tambores, peso, pt = c.get("tambores"), _f(c.get("peso_tambor_kg")), _f(c.get("pt_kg"))
    if tambores and peso and pt is not None:
        nominal = tambores * peso
        if abs(nominal - pt) > 1:
            avisos.append(f"Los kg de producto terminado de la hoja ({fmt_kg(pt)} kg) no son iguales a {tambores} tambores × {fmt_kg(peso)} kg ({fmt_kg(nominal)} kg).")
    for clave, etiqueta in (("sin_proveedor", "proveedor"), ("sin_procedencia", "procedencia"), ("sin_brix", "brix de recepción")):
        n = c.get(clave) or 0
        if n:
            avisos.append(f"{n} {'lote' if n == 1 else 'lotes'} sin {etiqueta} en la hoja.")
    return avisos


def fila_de(c) -> dict:
    """Una corrida lista para los cálculos (y para la tabla de detalle)."""
    suma = _f(c.get("suma_lotes_kg"))
    mp = _f(c.get("mp_kg"))
    if mp is None:
        mp = suma or 0.0
    pt = _f(c.get("pt_kg"))
    rend = _f(c.get("rendimiento"))
    if rend is None and pt and mp:
        rend = pt / mp
    return {
        "id": c["id"], "fecha": _dia(c["fecha"]).isoformat(), "nombre": nombre_de_codigo(c.get("codigo_lote_pt"), c["hoja"], c.get("nombre_manual")), "tipo": tipo_de(c), "variante": c.get("variante"),
        "codigo": c.get("codigo_lote_pt"), "mp_kg": mp, "neto_kg": _f(c.get("suma_neto_kg")) or mp, "pt_kg": pt, "rend": rend, "tambores": c.get("tambores"),
        "n_lotes": c.get("n_lotes") or 0, "horas": _f(c.get("horas_pulpeado")), "volumen_l": _f(c.get("volumen_litros")),
        "brix_tk": _f(c.get("brix_tk")), "peso_tambor_kg": _f(c.get("peso_tambor_kg")),
    }


def _kpis(filas, paradas=()) -> dict:
    ids = {f["id"] for f in filas}
    ps = [p for p in paradas if p["corrida_id"] in ids]
    con_mp = [f for f in filas if f["mp_kg"] > 0]
    mp = sum(f["mp_kg"] for f in filas)
    con_rend = [f for f in filas if f["rend"] is not None and f["mp_kg"] > 0]
    mp_rend = sum(f["mp_kg"] for f in con_rend)
    return {
        "mp_kg": round(mp, 3),
        "neto_kg": round(sum(f["neto_kg"] for f in filas), 3),         # el peso de la fruta sin el descuento
        "corridas": len(filas),
        "promedio_kg": round(mp / len(con_mp), 3) if con_mp else 0.0,
        "pt_kg": round(sum(f["pt_kg"] or 0 for f in filas), 3),
        "con_pt": sum(1 for f in filas if f["pt_kg"]),
        "tambores": sum(f["tambores"] or 0 for f in filas),
        "rend": round(sum(f["rend"] * f["mp_kg"] for f in con_rend) / mp_rend, 4) if mp_rend else None,
        # una parada que afectó a dos corridas en paralelo se cuenta una sola vez en el tiempo parado (y aparte, la suma por corrida)
        "min_parado": round(minutos_de_planta((p.get("hora_inicio"), p.get("hora_fin")) for p in ps), 1),
        "min_parado_suma": round(sum(_min_parada(p) for p in ps), 1),
        "n_paradas": len(ps),
    }


def _por_tipo(filas) -> list:
    acc = {}
    for f in filas:
        d = acc.setdefault(f["tipo"], {"corridas": 0, "mp_kg": 0.0, "con_mp": 0, "rend_mp": 0.0, "rend_pond": 0.0, "n_rend": 0, "pt_kg": 0.0, "tambores": 0})
        d["corridas"] += 1
        d["mp_kg"] += f["mp_kg"]
        d["tambores"] += f["tambores"] or 0
        if f["mp_kg"] > 0:
            d["con_mp"] += 1
        if f["pt_kg"]:
            d["pt_kg"] += f["pt_kg"]
        if f["rend"] is not None and f["mp_kg"] > 0:
            d["rend_mp"] += f["mp_kg"]
            d["rend_pond"] += f["rend"] * f["mp_kg"]
            d["n_rend"] += 1
    salida = []
    for t in [t for t in TIPOS if t in acc] + ([OTRO] if OTRO in acc else []):
        d = acc[t]
        salida.append({
            "tipo": t, "corridas": d["corridas"], "mp_kg": round(d["mp_kg"], 3),
            "promedio_kg": round(d["mp_kg"] / d["con_mp"], 3) if d["con_mp"] else 0.0,
            "rend": round(d["rend_pond"] / d["rend_mp"], 4) if d["rend_mp"] else None,
            "n_rend": d["n_rend"], "pt_kg": round(d["pt_kg"], 3), "tambores": d["tambores"],
        })
    return salida


def ultima_por_tipo(filas, antes_de: date) -> dict:
    """Para cada tipo, la última corrida (anterior a `antes_de`) con rendimiento y MP: es la referencia del «vs la corrida anterior»."""
    ultima = {}
    for f in sorted(filas, key=lambda x: (x["fecha"], x["id"])):
        if f["fecha"] < antes_de.isoformat() and f["rend"] is not None and f["mp_kg"] > 0:
            ultima[f["tipo"]] = f
    return ultima


def _top_por(entregas, ids, campo, limite) -> list:
    """Los que más kg entregaron. Un mismo nombre escrito de varias formas se suma y se muestra con la forma más usada."""
    acc = defaultdict(float)
    formas = defaultdict(lambda: defaultdict(float))
    for r in entregas:
        if r["corrida_id"] in ids and r.get("kg") is not None:
            nombre = (r.get(campo) or "").strip() or "Sin especificar"
            k = clave_nombre(nombre)
            acc[k] += float(r["kg"])
            formas[k][nombre] += float(r["kg"])
    items = sorted(acc.items(), key=lambda kv: kv[1], reverse=True)
    salida = [{"nombre": max(formas[k].items(), key=lambda kv: kv[1])[0], "kg": round(kg, 3)} for k, kg in items[:limite] if kg > 0]
    resto = sum(kg for _, kg in items[limite:])
    if resto > 0:
        salida.append({"nombre": f"Otras ({len(items) - limite})", "kg": round(resto, 3)})
    return salida


def armar(corridas, entregas, desde: date, hasta: date, tipo, limites: dict, paradas=None) -> dict:
    """Panel de producción de [desde, hasta] con la comparación contra el período anterior de igual duración.

    `corridas`: TODAS las corridas (la campaña es corta; así salen también las anteriores para comparar el rendimiento).
    `entregas`: filas {corrida_id, proveedor, procedencia, kg} (kg con descuento) de todos los lotes.
    `paradas`: filas {corrida_id, hora_inicio, hora_fin, area_proceso, tipo_parada} de las paradas de esas corridas."""
    paradas = paradas or []
    ant_desde, ant_hasta = ventana_anterior(desde, hasta)
    hay_anterior = limites.get("primera") is not None and ant_hasta >= _dia(limites["primera"])

    filas = [fila_de(c) for c in corridas]
    actual = [f for f in filas if desde.isoformat() <= f["fecha"] <= hasta.isoformat()]
    previo = [f for f in filas if ant_desde.isoformat() <= f["fecha"] <= ant_hasta.isoformat()]

    def filtrar(lista):
        return [f for f in lista if tipo is None or f["tipo"] == tipo]

    sel, sel_prev = filtrar(actual), filtrar(previo)
    ids_sel = {f["id"] for f in sel}
    paradas_sel = [p for p in paradas if p["corrida_id"] in ids_sel]
    gran = granularidad(desde, hasta)
    min_por_corrida = {}
    for p in paradas:
        min_por_corrida[p["corrida_id"]] = min_por_corrida.get(p["corrida_id"], 0.0) + _min_parada(p)
    for f in actual:
        f["min_parado"] = round(min_por_corrida.get(f["id"], 0.0), 1)

    serie = _serie(sel, desde, hasta, gran)
    for bloque, neto in zip(serie, _serie([{**f, "mp_kg": f["neto_kg"]} for f in sel], desde, hasta, gran)):
        bloque["neto_kg"] = neto["mp_kg"]
    por_tipo = _por_tipo(actual)
    ultimas = ultima_por_tipo(filas, desde)
    for t in por_tipo:
        u = ultimas.get(t["tipo"])
        t["rend_anterior"] = u["rend"] if u else None
        t["corrida_anterior"] = {"nombre": u["nombre"], "fecha": u["fecha"]} if u else None

    return {
        "periodo": {"desde": desde.isoformat(), "hasta": hasta.isoformat(), "dias": (hasta - desde).days + 1, "gran": gran},
        "anterior": {"desde": ant_desde.isoformat(), "hasta": ant_hasta.isoformat()} if hay_anterior else None,
        "limites": limites,
        "tipo": tipo,
        "total_periodo": {"mp_kg": round(sum(f["mp_kg"] for f in actual), 3), "corridas": len(actual)},   # todos los tipos, sin redondear antes de sumar
        "kpis": _kpis(sel, paradas),
        "kpis_anterior": _kpis(sel_prev, paradas) if hay_anterior else None,
        "por_tipo": por_tipo,
        "serie": serie,
        "corridas": sorted(sel, key=lambda f: (f["fecha"], f["id"]), reverse=True),
        "proveedores": _top_por(entregas, ids_sel, "proveedor", 10),
        "procedencias": _top_por(entregas, ids_sel, "procedencia", 8),
        "paradas": {
            "total_min": _kpis(sel, paradas)["min_parado"],
            "n": len(paradas_sel),
            "por_area": _top(paradas_sel, "area_proceso"),
            "por_tipo": _top(paradas_sel, "tipo_parada"),
        },
    }


# ------------------------------------------------------------------------------------------------ fruta recibida (lotes)
def armar_lotes(lotes, desde: date, hasta: date, limites: dict, recepcion=None, hoy: date = None, recepcion_stock=None) -> dict:
    """Pantalla «Lotes recibidos»: la fruta que llegó en [desde, hasta] y su calidad.

    `lotes`: uno por número de lote (lo que devuelve `lista_lotes`). En maracuyá no hay saldo ni ubicación por lote, así que
    aquí no hay «stock en planta»: se muestra lo recibido, con su Brix (ponderado por kg) y el descuento aplicado por la fruta.
    La fecha de un lote es la de su ingreso; si la hoja no la trae, la de la última corrida en que se usó.

    `recepcion` (opcional): los lotes de la hoja de recepción de Google (maracuya_recepcion). Los que todavía no figuran en ninguna
    corrida se suman a lo recibido, y con ellos se arma el stock en planta (EN ESPERA y SALDO) de hoy."""
    recepcion = recepcion or []
    rec_stock = recepcion if recepcion_stock is None else recepcion_stock
    estado_hoja = {r["lote_numero"]: r.get("estado") for r in recepcion}
    usados = {l["numero"] for l in lotes}
    lotes = list(lotes) + [{
        "numero": r["lote_numero"], "fecha_ingreso": r.get("fecha_ingreso"), "proveedor": r.get("proveedor"), "procedencia": r.get("procedencia"),
        "neto_kg": r.get("peso_neto_kg") or 0.0, "con_dscto_kg": 0.0, "brix_recepcion": r.get("brix_recepcion"), "corridas": 0, "ultima": None,
    } for r in recepcion if r["lote_numero"] not in usados and r.get("fecha_ingreso")]
    filas = []
    for l in lotes:
        f = _dia(l.get("fecha_ingreso")) or _dia((l.get("ultima") or {}).get("fecha"))
        if f is not None:
            filas.append({**l, "_f": f})
    ant_desde, ant_hasta = ventana_anterior(desde, hasta)
    primera = min((x["_f"] for x in filas), default=None)
    hay_anterior = primera is not None and ant_hasta >= primera

    def recibidos(a, b):
        return [x for x in filas if a <= x["_f"] <= b]

    def calidad(sel):
        neto = sum(x.get("neto_kg") or 0.0 for x in sel)
        con = sum(x.get("con_dscto_kg") or 0.0 for x in sel)
        neto_desc = sum(x.get("neto_kg") or 0.0 for x in sel if (x.get("con_dscto_kg") or 0) > 0)       # el descuento solo se mide en lo ya procesado
        pares = [(x["neto_kg"], x["brix_recepcion"]) for x in sel if x.get("brix_recepcion") is not None and x.get("neto_kg")]
        w = sum(p for p, _ in pares)
        return {
            "kg": round(neto, 1), "con_dscto_kg": round(con, 1), "lotes": len(sel),
            "brix": round(sum(p * b for p, b in pares) / w, 2) if w > 0 else None,
            "dscto_pct": round((1 - con / neto_desc) * 100, 2) if neto_desc > 0 and con > 0 else None,
            "dscto_kg": round(neto_desc - con, 1) if neto_desc > 0 and con > 0 else None,
        }

    actual = recibidos(desde, hasta)
    gran = granularidad(desde, hasta)
    cubos = {d: {"clave": d.isoformat(), "kg": 0.0, "lotes": 0} for d in _bloques(desde, hasta, gran)}
    for x in actual:
        c = cubos.get(_inicio_bloque(x["_f"], gran))
        if c is not None:
            c["kg"] += x.get("neto_kg") or 0.0
            c["lotes"] += 1
    serie = []
    for d in sorted(cubos):
        c = cubos[d]
        c["kg"] = round(c["kg"], 1)
        c["hasta"] = min(_siguiente_bloque(d, gran) - timedelta(days=1), hasta).isoformat()
        serie.append(c)

    def agrupar(campo, limite):
        grupos, formas = defaultdict(list), defaultdict(lambda: defaultdict(float))
        for x in actual:
            nombre = (x.get(campo) or "").strip() or "Sin especificar"
            k = clave_nombre(nombre)
            grupos[k].append(x)
            formas[k][nombre] += x.get("neto_kg") or 0.0
        salida = [{"nombre": max(formas[k].items(), key=lambda kv: kv[1])[0], **calidad(v)} for k, v in grupos.items()]
        salida.sort(key=lambda g: g["kg"], reverse=True)
        return salida[:limite]

    detalle = [{
        "numero": x["numero"], "fecha": x["_f"].isoformat(), "proveedor": x.get("proveedor"), "procedencia": x.get("procedencia"),
        "neto_kg": round(x.get("neto_kg") or 0.0, 1), "con_dscto_kg": round(x.get("con_dscto_kg") or 0.0, 1),
        "brix": x.get("brix_recepcion"), "corridas": x.get("corridas") or 0,
        "ultima": (x.get("ultima") or {}).get("nombre"), "estado": estado_hoja.get(x["numero"]),
    } for x in sorted(actual, key=lambda x: (x["_f"], x["numero"]), reverse=True)]

    # ---- stock en planta de hoy (solo si hay hoja de recepción conectada)
    stock = {"hay": False}
    if rec_stock:
        hoy = hoy or date.today()
        en_planta = [r for r in rec_stock if (r.get("estado") or "") in ("EN ESPERA", "SALDO", "EN PROCESO")]
        def kg(r):
            return r.get("saldo_kg") if r.get("saldo_kg") is not None else None
        por_estado = []
        for e, etq in (("EN ESPERA", "En espera"), ("SALDO", "Con saldo"), ("EN PROCESO", "En proceso")):
            sel = [r for r in en_planta if r["estado"] == e]
            if sel:
                por_estado.append({"nombre": etq, "kg": round(sum(kg(r) or 0.0 for r in sel), 1), "lotes": len(sel)})
        lista = []
        for r in sorted(en_planta, key=lambda r: (r.get("fecha_ingreso") or "9999", r["lote_numero"])):
            f = _dia(r.get("fecha_ingreso"))
            lista.append({"numero": r["lote_numero"], "proveedor": r.get("proveedor"), "procedencia": r.get("procedencia"), "estado": r["estado"],
                          "ubicacion": r.get("ubicacion"), "saldo_kg": kg(r), "peso_neto_kg": r.get("peso_neto_kg"),
                          "dias": (hoy - f).days if f else None, "brix": r.get("brix_recepcion")})
        stock = {"hay": True, "kg": round(sum(kg(r) or 0.0 for r in en_planta), 1), "lotes": len(en_planta), "por_estado": por_estado,
                 "lotes_planta": lista[:60], "sin_kg": sum(1 for r in en_planta if kg(r) is None)}

    return {
        "periodo": {"desde": desde.isoformat(), "hasta": hasta.isoformat(), "dias": (hasta - desde).days + 1, "gran": gran},
        "anterior": {"desde": ant_desde.isoformat(), "hasta": ant_hasta.isoformat()} if hay_anterior else None,
        "limites": limites,
        "recibida": calidad(actual),
        "recibida_anterior": calidad(recibidos(ant_desde, ant_hasta)) if hay_anterior else None,
        "serie": serie,
        "proveedores": agrupar("proveedor", 12),
        "procedencias": agrupar("procedencia", 8),
        "lotes": detalle[:200],
        "total_lotes": len(detalle),
        "stock": stock,
    }
