"""Reportes de la campaña maracuyá: PDF de una corrida, PDF de un período y Excel de trazabilidad de una corrida.

Mismo aspecto y mismas piezas que los de naranja (reporte_base.py y reporte_graficos.py), pero con lo que tiene esta campaña:
lotes de fruta, producto terminado (pulpa en tambores), semilla y cáscara, más las paradas y la medición de tanques de la corrida.
Son funciones puras: reciben los datos ya leídos y devuelven los bytes del archivo.
"""
import re
from datetime import datetime
from io import BytesIO
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, KeepTogether, Paragraph, Spacer, Table, TableStyle

from reporte_base import (
    FOREST_2, OK, OK_BG, PAGE_W, MARGIN, TEXT, WARN, WARN_BG,
    encabezado, fmt_fecha, fmt_kg, fmt_minutos, fmt_num, fmt_tambores, header_footer, kpi_card, nuevo_doc, seccion, style_footnote, style_kpi_label, style_section, tabla,
)
from reporte_graficos import Anillo, BarraCelda, BarrasH, ColumnasApiladas, SERIE_AZUL, color_tipo, corto_proveedor
from reporte_periodo import _columnas_de_tiempo
from reporte_corrida import _grafico_tanques, _tabla_mediciones, _tabla_paradas

# ancho que de verdad tiene el área de contenido: el marco de la página deja 6 pt de relleno a cada lado
ANCHO_UTIL = PAGE_W - 2 * MARGIN - 12
TIPOS_ORDEN = ["JSA", "JCC", "JSC"]
CAMP = HexColor("#E0B21E")      # amarillo de la campaña, para las barras de paradas


def _grafico_paradas_por_area(paradas):
    """Barras del tiempo parado por área (solo con 2 o más áreas), en el amarillo de la campaña."""
    acc = {}
    for p in paradas:
        if p.get("duracion_minutos") is not None:
            k = p.get("area_proceso") or "Sin especificar"
            acc[k] = acc.get(k, 0.0) + float(p["duracion_minutos"])
    if len(acc) < 2:
        return None
    total = sum(acc.values()) or 1
    return BarrasH(ANCHO_UTIL, [{"etiqueta": k, "valor": v, "texto": fmt_minutos(v), "nota": f"{v / total * 100:.0f} %", "color": CAMP}
                                for k, v in sorted(acc.items(), key=lambda kv: kv[1], reverse=True)[:8]], ancho_etq=110)


def _f(v):
    return float(v) if v is not None else None


def brix_promedio_tanques(mediciones):
    """(Brix promedio de los tanques, si se contaron los litros) o (None, False) si no hay mediciones. Cada tanque pesa según sus
    litros, como en la página de Tanques; si a alguno le faltan los litros, es la suma de los Brix finales entre el número de tanques."""
    pares = [(_f(m.get("brix_final")), _f(m.get("litros"))) for m in (mediciones or []) if _f(m.get("brix_final"))]
    if not pares:
        return None, False
    if all(litros and litros > 0 for _, litros in pares):
        return sum(b * litros for b, litros in pares) / sum(litros for _, litros in pares), True
    return sum(b for b, _ in pares) / len(pares), False


def _pct(r):
    return "—" if r is None else f"{float(r) * 100:.2f} %"


def _grid_kpis(kpis):
    """Hasta 4 tarjetas por fila, repartidas parejo; cada fila ocupa todo el ancho, así no quedan huecos."""
    n_filas = -(-len(kpis) // 4) or 1
    base, extra = divmod(len(kpis), n_filas)
    bloques, i = [], 0
    for f in range(n_filas):
        fila = kpis[i:i + base + (1 if f < extra else 0)]
        i += len(fila)
        ancho = ANCHO_UTIL / len(fila)
        t = Table([[kpi_card(etq, valor, ancho - 6, color_valor=color) for etq, valor, color in fila]], colWidths=[ancho] * len(fila), spaceBefore=4)
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        bloques.append(t)
    return KeepTogether(bloques)


def _junto(valor: str, detalle: str) -> str:
    """Un dato principal con otro en chico al costado, para usar una sola tarjeta."""
    return f'{valor}  <font size="9" color="#6B6B63">{detalle}</font>'


def _alto(f) -> float:
    """Lo que mide de alto un elemento del reporte, con sus márgenes."""
    if isinstance(f, CondPageBreak):
        return 0
    return f.wrap(ANCHO_UTIL, 10000)[1] + f.getSpaceBefore() + f.getSpaceAfter()


def _secciones_juntas(story: list) -> list:
    """Ningún título se queda en una página con su tabla o gráfico en la siguiente: la sección corta pasa entera y la larga solo
    empieza donde quepan su título, lo que va antes de la tabla, el encabezado y dos filas."""
    es_titulo = lambda f: isinstance(f, Paragraph) and f.style.name == style_section.name
    inicios = [i for i, f in enumerate(story) if es_titulo(f)]
    if not inicios:
        return story
    antes = lambda i: i - 1 if i and isinstance(story[i - 1], CondPageBreak) else i
    salida = story[:antes(inicios[0])]
    for n, ini in enumerate(inicios):
        fin = antes(inicios[n + 1]) if n + 1 < len(inicios) else len(story)
        while fin > ini + 1 and isinstance(story[fin - 1], Spacer):
            fin -= 1
        bloque = [x for f in story[ini:fin] for x in (f._content if isinstance(f, KeepTogether) else [f])]   # un grupo dentro de otro salta de página
        resto = story[fin:antes(inicios[n + 1]) if n + 1 < len(inicios) else len(story)]
        if sum(_alto(f) for f in bloque) <= 100 * mm:
            salida += [KeepTogether(bloque)]
        else:
            minimo = 0
            for f in bloque:
                if isinstance(f, Table) and getattr(f, "repeatRows", 0):
                    f.wrap(ANCHO_UTIL, 10000)
                    minimo += sum(f._rowHeights[:3])
                    break
                minimo += _alto(f)
                if minimo > 100 * mm:
                    break
            salida += [CondPageBreak(min(minimo + 4 * mm, 200 * mm))] + bloque
        salida += resto
    return salida


def _anillo_y_barras(rend, mp, pt):
    ancho_anillo = 38 * mm
    par = Table([[
        Anillo(30 * mm, rend, f"{rend * 100:.1f} %", "Rendimiento"),
        BarrasH(ANCHO_UTIL - ancho_anillo, [
            {"etiqueta": "MP procesada", "valor": mp, "texto": f"{fmt_kg(mp)} kg", "color": FOREST_2},
            {"etiqueta": "Producto terminado", "valor": pt, "texto": f"{fmt_kg(pt)} kg", "nota": f"{rend * 100:.1f} % de la MP", "color": SERIE_AZUL},
        ], ancho_etq=96),
    ]], colWidths=[ancho_anillo, ANCHO_UTIL - ancho_anillo])
    par.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (0, 0), "LEFT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return par


# ---------------------------------------------------------------------------
# PDF de una corrida
# ---------------------------------------------------------------------------
def _tabla_lotes(lotes):
    maximo = max((_f(l.get("peso_con_dscto_kg")) or 0 for l in lotes), default=0)
    filas = []
    for l in lotes:
        kg = _f(l.get("peso_con_dscto_kg"))
        nota = f"-{fmt_kg(l['kg_dscto'])} dscto." if l.get("kg_dscto") else None
        filas.append([
            f"#{l['lote_numero']}",
            l.get("proveedor") or "—",
            l.get("procedencia") or "—",
            fmt_fecha(l.get("fecha_ingreso")) if l.get("fecha_ingreso") else "—",
            BarraCelda(43 * mm - 12, kg, maximo, FOREST_2, fmt_kg(kg), nota=nota) if kg is not None else "pendiente",
            fmt_num(_f(l.get("brix_recepcion")), 2),
            fmt_num(_f(l.get("brix_linea")), 2),
        ])
    return tabla(["Lote", "Proveedor", "Procedencia", "Ingreso", "Kg usados", "Brix rec.", "Brix línea"], filas,
                 [17 * mm, 34 * mm, 25 * mm, 21 * mm, 42 * mm, 16 * mm, 17 * mm], align_derecha_desde=5)


def _detalle_producto(p):
    """«9 tambores × 250 kg · 2,300 L» a partir de un producto registrado en la corrida."""
    tambores, peso, litros = _f(p.get("tambores")), _f(p.get("peso_tambor_kg")), _f(p.get("volumen_litros"))
    return " · ".join(x for x in (
        f"{fmt_tambores(tambores)} {'tambor' if tambores == 1 else 'tambores'}" + (f" × {fmt_kg(peso)} kg" if peso else "") if tambores else None,
        f"{fmt_kg(litros)} L" if litros else None,
        p.get("observaciones") or None,
    ) if x) or "—"


def jugo_obtenido(corrida: dict, mediciones) -> Optional[float]:
    """Litros de jugo de la corrida: el volumen anotado en la corrida y, si no hay, la suma de los litros de sus tanques."""
    anotado = _f(corrida.get("volumen_litros"))
    return anotado or (sum(_f(m.get("litros")) or 0 for m in mediciones or []) or None)


def jugo_simple(corrida: dict, lotes: list, mediciones) -> Optional[dict]:
    """Los datos del jugo simple, calculados como en la hoja de planta (y en el Excel de la corrida): masa = litros × densidad, donde la
    densidad es la anotada en la corrida o la de la tabla según el Brix de los tanques; el rendimiento es la masa entre la MP."""
    import maracuya_ficha_xlsx as ficha
    litros = jugo_obtenido(corrida, mediciones)
    if not litros:
        return None
    brix = brix_promedio_tanques(mediciones)[0]
    brix = round(brix, 2) if brix is not None else (_f(corrida.get("brix_tk")) or None)
    if brix is None:                                        # sin tanques: el Brix de línea de los lotes, ponderado por sus kg
        pares = [(_f(l.get("peso_neto_kg")), _f(l.get("brix_linea"))) for l in lotes]
        kg = sum(p for p, b in pares if p and b)
        brix = sum(p * b for p, b in pares if p and b) / kg if kg else None
    densidad = _f(corrida.get("densidad")) or ficha.densidad_para(brix) or ficha.DENSIDAD_USUAL
    masa = litros * densidad
    con = _f(corrida.get("mp_kg")) or sum(_f(l.get("peso_con_dscto_kg")) or 0 for l in lotes)
    neto = sum(_f(l.get("peso_neto_kg")) or 0 for l in lotes)
    return {"litros": litros, "brix": brix, "densidad": densidad, "masa_kg": masa,
            "rend": masa / con if con else None, "rend_neto": masa / neto if neto else None}


def generar_reporte_corrida_pdf(corrida: dict, lotes: list, alertas=None, paradas=None, mediciones=None, productos=None) -> bytes:
    """corrida y lotes: como los devuelve maracuya_registro.detalle_corrida. alertas: textos de diferencias que conviene revisar.
    paradas: las de maracuya_paradas.listar (con duracion_minutos); mediciones: las de maracuya_tanques.listar."""
    paradas, mediciones, productos = paradas or [], mediciones or [], productos or []
    buf = BytesIO()
    nombre = corrida.get("nombre") or corrida.get("hoja") or "Corrida"
    doc = nuevo_doc(buf, f"Cuadre - {nombre}")

    suma = sum(_f(l.get("peso_con_dscto_kg")) or 0 for l in lotes)
    mp = _f(corrida.get("mp_kg")) or (suma or None)
    pt = _f(corrida.get("pt_kg"))
    rend = _f(corrida.get("rendimiento")) or (pt / mp if pt and mp else None)
    horas = _f(corrida.get("horas_pulpeado"))
    tambores, peso_t = corrida.get("tambores"), _f(corrida.get("peso_tambor_kg"))
    abierta = corrida.get("estado") == "abierta"

    story = [
        encabezado("Cuadre de corrida · maracuyá", nombre,
                   fmt_fecha(corrida.get('fecha')),
                   ("En curso", WARN, WARN_BG) if abierta else ("Cerrada", OK, OK_BG)),
        Spacer(1, 6 * mm),
        *seccion("Resumen"),
    ]
    kpis = [("MP procesada", f"{fmt_kg(mp)} kg" if mp else "—", TEXT), ("Lotes de fruta", str(len(lotes)), TEXT)]
    brix_tk = brix_promedio_tanques(mediciones)[0]
    if brix_tk is not None:
        kpis.append(("Brix prom. tanques", fmt_num(brix_tk, 2), TEXT))
    elif _f(corrida.get("brix_tk")):
        kpis.append(("Brix del tanque", fmt_num(_f(corrida["brix_tk"]), 1), TEXT))
    if horas:
        kpis.append(("Horas de pulpeado", fmt_num(horas, 1), TEXT))
        if mp:
            kpis.append(("MP por hora", f"{fmt_kg(mp / horas)} kg", TEXT))
    paradas_cerradas = [p for p in paradas if p.get("duracion_minutos") is not None]
    min_parado = sum(float(p["duracion_minutos"]) for p in paradas_cerradas)
    if paradas:
        kpis.append(("Tiempo parado", fmt_minutos(min_parado) + (" · hay una en curso" if len(paradas_cerradas) < len(paradas) else ""), TEXT))
    if _f(corrida.get("semilla_kg")):
        kpis.append(("Semilla", f"{fmt_kg(corrida['semilla_kg'])} kg", TEXT))
    if _f(corrida.get("cascara_kg")):
        kpis.append(("Cáscara", f"{fmt_kg(corrida['cascara_kg'])} kg", TEXT))
    # los datos que van juntos comparten tarjeta: litros con su masa, producto con sus tambores y el rendimiento de jugo con y sin descuento
    js = jugo_simple(corrida, lotes, mediciones)
    if js:
        kpis.append(("Jugo obtenido", _junto(f"{fmt_kg(js['litros'])} L", f"{fmt_kg(js['masa_kg'])} kg"), TEXT))
    detalle_tambores = (f"{fmt_tambores(tambores)}" + (f" × {fmt_kg(peso_t)} kg" if peso_t else " tambores")) if tambores else ""
    if pt:
        kpis.append(("Producto terminado", _junto(f"{fmt_kg(pt)} kg", detalle_tambores) if detalle_tambores else f"{fmt_kg(pt)} kg", TEXT))
    elif tambores:
        kpis.append(("Tambores", detalle_tambores, TEXT))
    if js and js["rend"] is not None:
        valor = _pct(js["rend"])
        kpis.append(("Rendimiento de jugo simple", _junto(valor, f"{_pct(js['rend_neto'])} sin dscto.") if js["rend_neto"] is not None else valor, TEXT))
    story.append(_grid_kpis(kpis))
    story.append(Spacer(1, 6 * mm))

    if rend and pt and mp:
        story.extend(seccion("Rendimiento de producción"))
        story.append(_anillo_y_barras(rend, mp, pt))
        story.append(Spacer(1, 3 * mm))

    story.extend(seccion(f"Lotes de fruta consumidos ({len(lotes)})", largo=True))
    story.append(_tabla_lotes(lotes) if lotes else Paragraph("Todavía no hay lotes de fruta registrados en esta corrida.", style_footnote))
    if lotes:
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph(f"Suma de los lotes: {fmt_kg(suma)} kg.", style_footnote))

    salidas = []
    if productos:                                   # los que se registran en la corrida (producto terminado, saldos, enjuagues…)
        for p in productos:
            salidas.append([p.get("producto") or "—", _detalle_producto(p), fmt_kg(_f(p.get("pt_kg"))) if _f(p.get("pt_kg")) else "—"])
    elif pt:
        detalle = " · ".join(x for x in (
            f"{fmt_tambores(tambores)} tambores" + (f" × {fmt_kg(peso_t)} kg" if peso_t else "") if tambores else None,
            f"{fmt_kg(corrida['volumen_litros'])} L" if _f(corrida.get("volumen_litros")) else None,
        ) if x)
        salidas.append(["Producto terminado", detalle or "—", fmt_kg(pt)])
    if _f(corrida.get("semilla_kg")):
        salidas.append(["Semilla", "Subproducto", fmt_kg(corrida["semilla_kg"])])
    if _f(corrida.get("cascara_kg")):
        salidas.append(["Cáscara", "Subproducto", fmt_kg(corrida["cascara_kg"])])
    if salidas:
        story.append(Spacer(1, 3 * mm))
        story.extend(seccion(f"Productos de salida ({len(salidas)})"))
        story.append(tabla(["Producto", "Detalle", "Kg"], salidas, [70 * mm, 74 * mm, 24 * mm], align_derecha_desde=2))

    if mediciones:
        story.append(Spacer(1, 3 * mm))
        story.extend(seccion(f"Medición de tanques ({len(mediciones)})", largo=len(mediciones) >= 6))
        g_tanques = _grafico_tanques(mediciones)
        if g_tanques:
            story.append(g_tanques)
            story.append(Spacer(1, 3 * mm))
        story.append(_tabla_mediciones(mediciones))
        if brix_tk is not None:
            story.append(Spacer(1, 2 * mm))
            story.append(Paragraph(f"<b>Brix promedio de los tanques: {fmt_num(brix_tk, 2)} °Bx</b>", style_footnote))

    if paradas:
        story.append(Spacer(1, 3 * mm))
        story.extend(seccion(f"Paradas registradas ({len(paradas)})", largo=len(paradas) >= 6))
        g_area = _grafico_paradas_por_area(paradas)
        if g_area:
            story.append(Paragraph("Tiempo parado por área", style_kpi_label))
            story.append(Spacer(1, 2 * mm))
            story.append(g_area)
            story.append(Spacer(1, 4 * mm))
        t_paradas = _tabla_paradas(sorted(paradas, key=lambda p: p.get("hora_inicio") or ""))
        t_paradas._argW = [a * mm for a in (23, 23, 20, 28, 21, 63)]      # la falla más ancha: cada parada ocupa menos renglones
        t_paradas.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        story.append(t_paradas)

    if alertas:
        story.append(Spacer(1, 3 * mm))
        story.extend(seccion("Diferencias para revisar"))
        for a in alertas:
            story.append(Paragraph(f"• {a}", style_footnote))
            story.append(Spacer(1, 1 * mm))

    doc.build(_secciones_juntas(story), onFirstPage=lambda c, d: header_footer(c, d, nombre), onLaterPages=lambda c, d: header_footer(c, d, nombre))
    return buf.getvalue()


def completar_periodo(conn, d: dict) -> dict:
    """Agrega a cada corrida su jugo (`jugo`), el Brix promedio de sus tanques (`brix_tanques`) y sus productos de salida (`productos`).
    Lo usan el PDF del período y Trazabilidad."""
    from sqlalchemy import text
    import maracuya_productos as prod
    ids = [c["id"] for c in d["corridas"]]
    if not ids:
        return d

    def por_corrida(sql):
        salida = {}
        for r in conn.execute(text(sql), {"ids": ids}):
            salida.setdefault(r.corrida_id, []).append(dict(r._mapping))
        return salida

    fichas = por_corrida("SELECT id AS corrida_id, volumen_litros, densidad, brix_tk, mp_kg FROM my_corridas WHERE id = ANY(:ids)")
    lotes = por_corrida("SELECT corrida_id, peso_neto_kg, peso_con_dscto_kg, brix_linea FROM my_corrida_lotes WHERE corrida_id = ANY(:ids)")
    tanques = por_corrida("SELECT corrida_id, litros, brix_final FROM my_mediciones_tanque WHERE corrida_id = ANY(:ids)")
    productos = prod.por_corridas(conn, ids)
    for c in d["corridas"]:
        ficha = (fichas.get(c["id"]) or [{}])[0]
        brix = brix_promedio_tanques(tanques.get(c["id"], []))[0]
        c["brix_tanques"] = round(brix, 2) if brix is not None else (_f(ficha.get("brix_tk")) or None)
        c["jugo"] = jugo_simple(ficha, lotes.get(c["id"], []), tanques.get(c["id"], []))
        c["productos"] = productos.get(c["id"], [])
    return d


def _totales_de_jugo(corridas: list) -> Optional[dict]:
    """Litros y masa de jugo del período; el rendimiento compara la masa con la MP de las corridas que tienen jugo anotado."""
    con = [c for c in corridas if c.get("jugo")]
    if not con:
        return None
    masa = sum(c["jugo"]["masa_kg"] for c in con)
    mp = sum(c.get("mp_kg") or 0 for c in con)
    neto = sum(c.get("neto_kg") or 0 for c in con)
    return {"litros": sum(c["jugo"]["litros"] for c in con), "masa_kg": masa, "rend": masa / mp if mp else None, "rend_neto": masa / neto if neto else None}


def _productos_del_periodo(corridas: list) -> list:
    """[producto, tambores, kg] sumados en el período. Una corrida sin lista de productos aporta su producto terminado."""
    total = {}
    for c in corridas:
        filas = c.get("productos") or ([{"producto": "Producto terminado", "tambores": c.get("tambores"), "pt_kg": c.get("pt_kg")}] if c.get("pt_kg") else [])
        for p in filas:
            t = total.setdefault(p["producto"], [0.0, 0.0])
            t[0] += _f(p.get("tambores")) or 0
            t[1] += _f(p.get("pt_kg")) or 0
    return [[nombre, t, kg] for nombre, (t, kg) in sorted(total.items(), key=lambda x: -x[1][1])]


# ---------------------------------------------------------------------------
# PDF de un período (a partir de lo mismo que arma el panel de Dashboards)
# ---------------------------------------------------------------------------
def generar_reporte_periodo_pdf(d: dict) -> bytes:
    """d: lo que devuelve maracuya.dashboard() para el período (kpis, por_tipo, corridas, proveedores, procedencias)."""
    buf = BytesIO()
    desde = datetime.fromisoformat(d["periodo"]["desde"][:10]).date()
    hasta = datetime.fromisoformat(d["periodo"]["hasta"][:10]).date()
    doc = nuevo_doc(buf, f"Resumen de producción de maracuyá {desde} a {hasta}")
    k, corridas = d["kpis"], d["corridas"]
    mp_total = _f(k.get("mp_kg")) or 0.0

    story = [
        encabezado("Resumen de producción · maracuyá", "Por período", f"{fmt_fecha(desde)} — {fmt_fecha(hasta)}"),
        Spacer(1, 2 * mm),
        *seccion("Resumen"),
    ]
    n_corridas = str(k.get("corridas") or 0)
    kpis = [("MP procesada", f"{fmt_kg(mp_total)} kg", TEXT),
            ("Corridas", _junto(n_corridas, f"prom. {fmt_kg(k['promedio_kg'])} kg") if k.get("promedio_kg") else n_corridas, TEXT)]
    if k.get("rend") is not None:
        kpis.append(("Rendimiento", _pct(k["rend"]), TEXT))
    par = d.get("paradas") or {}
    if k.get("n_paradas"):
        kpis.append(("Tiempo parado", fmt_minutos(k.get("min_parado") or 0), TEXT))
    jugo = _totales_de_jugo(corridas)
    if jugo:
        kpis.append(("Jugo obtenido", _junto(f"{fmt_kg(jugo['litros'])} L", f"{fmt_kg(jugo['masa_kg'])} kg"), TEXT))
    if k.get("pt_kg"):
        kpis.append(("Producto terminado", _junto(f"{fmt_kg(k['pt_kg'])} kg", f"{fmt_tambores(k['tambores'])} tambores") if k.get("tambores") else f"{fmt_kg(k['pt_kg'])} kg", TEXT))
    if jugo and jugo["rend"] is not None:
        valor = _pct(jugo["rend"])
        kpis.append(("Rendimiento de jugo simple", _junto(valor, f"{_pct(jugo['rend_neto'])} sin dscto.") if jugo["rend_neto"] is not None else valor, TEXT))
    story.append(_grid_kpis(kpis))

    def tipo_de(c):
        return c["tipo"] if c["tipo"] in TIPOS_ORDEN else "Otro"

    columnas, etiquetas_t, clave_de, por_semana = _columnas_de_tiempo(desde, hasta)
    if corridas and mp_total > 0:
        presentes = [t for t in TIPOS_ORDEN + ["Otro"] if any(tipo_de(c) == t for c in corridas)]
        pos = {c: n for n, c in enumerate(columnas)}
        valores = [[0.0] * len(presentes) for _ in columnas]
        for c in corridas:
            dia = datetime.fromisoformat(c["fecha"][:10]).date()
            if clave_de(dia) in pos:
                valores[pos[clave_de(dia)]][presentes.index(tipo_de(c))] += c["mp_kg"] or 0
        story.append(Spacer(1, 2 * mm))
        story.extend(seccion("MP procesada por semana" if por_semana else "MP procesada por día"))
        story.append(ColumnasApiladas(ANCHO_UTIL, 150, etiquetas_t, [(t, color_tipo(t)) for t in presentes], valores))

    if len(d.get("por_tipo") or []) > 1:           # con un solo tipo de proceso la sección solo repite el total
        story.append(Spacer(1, 2 * mm))
        story.extend(seccion("MP por tipo de proceso"))
        story.append(BarrasH(ANCHO_UTIL, [{
            "etiqueta": t["tipo"], "valor": t["mp_kg"], "texto": fmt_kg(t["mp_kg"]) + " kg",
            "nota": f"{t['corridas']} {'corrida' if t['corridas'] == 1 else 'corridas'}" + (f" · {t['mp_kg'] / mp_total * 100:.0f} %" if mp_total > 0 else "")
                    + (f" · rend. {_pct(t['rend'])}" if t.get("rend") is not None else ""),
            "color": color_tipo(t["tipo"]),
        } for t in d["por_tipo"]], ancho_etq=70))
        story.append(Spacer(1, 1 * mm))
        n_tot = (d.get("total_periodo") or {}).get("corridas", sum(t["corridas"] for t in d["por_tipo"]))
        story.append(Paragraph(f"Total del período (todos los tipos): {n_tot} {'corrida' if n_tot == 1 else 'corridas'} · {fmt_kg(mp_total)} kg", style_footnote))

    story.append(Spacer(1, 2 * mm))
    story.extend(seccion(f"Corridas del período ({len(corridas)})", largo=True))
    if corridas:
        maximo = max((c["mp_kg"] or 0 for c in corridas), default=0)
        filas = []
        for c in sorted(corridas, key=lambda c: (c["fecha"], c["id"])):
            js = c.get("jugo")
            filas.append([
                c["nombre"], BarraCelda(44 * mm - 12, c["mp_kg"] or 0, maximo, color_tipo(tipo_de(c)), fmt_kg(c["mp_kg"])),
                fmt_kg(js["litros"]) if js else "—", fmt_num(js["brix"], 2) if js and js["brix"] is not None else "—",
                _pct(js["rend"]) if js else "—", fmt_kg(c["pt_kg"]) if c.get("pt_kg") else "—", _pct(c.get("rend")),
            ])
        con_pt = [c for c in corridas if c.get("pt_kg") and c.get("mp_kg")]
        mp_pt = sum(c["mp_kg"] for c in con_pt)
        filas.append([f"Total ({len(corridas)})", fmt_kg(mp_total), fmt_kg(jugo["litros"]) if jugo else "—", "",
                      _pct(jugo["rend"]) if jugo else "—", fmt_kg(sum(c.get("pt_kg") or 0 for c in corridas)),
                      _pct(sum(c["pt_kg"] for c in con_pt) / mp_pt) if mp_pt else "—"])
        story.append(tabla(["Corrida", "MP kg", "Jugo L", "Brix TK", "Rend. jugo", "PT kg", "Rend. PT"], filas,
                           [30 * mm, 44 * mm, 20 * mm, 18 * mm, 24 * mm, 20 * mm, 22 * mm], align_derecha_desde=2))
    else:
        story.append(Paragraph("Ninguna corrida en este período.", style_footnote))

    salidas = _productos_del_periodo(corridas)
    if salidas:
        story.append(Spacer(1, 2 * mm))
        story.extend(seccion("Productos de salida del período"))
        story.append(tabla(["Producto", "Tambores", "Kg"], [[n, fmt_tambores(t) if t else "—", fmt_kg(kg) if kg else "—"] for n, t, kg in salidas],
                           [118 * mm, 30 * mm, 30 * mm], align_derecha_desde=1))

    if par.get("n"):
        story.append(Spacer(1, 2 * mm))
        story.extend(seccion(f"Paradas del período ({par['n']})"))
        medio = ANCHO_UTIL / 2
        columnas_par = []
        for titulo_p, clave_p in (("Tiempo parado por área", "por_area"), ("Tiempo parado por tipo", "por_tipo")):     # lado a lado
            items = par.get(clave_p) or []
            if not items:
                continue
            tot_p = sum(x["min"] for x in items) or 1
            columnas_par.append([Paragraph(titulo_p, style_kpi_label), Spacer(1, 2 * mm), BarrasH(medio - 8 * mm, [
                {"etiqueta": x["nombre"], "valor": x["min"], "texto": fmt_minutos(x["min"]), "nota": f"{x['min'] / tot_p * 100:.0f} %", "color": CAMP}
                for x in items], ancho_etq=78)])
        if columnas_par:
            t_par = Table([columnas_par], colWidths=[medio] * len(columnas_par), hAlign="LEFT")
            t_par.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6)]))
            story.append(t_par)

    for titulo, clave, ancho_etq in (
        ("Proveedores del período (por MP entregada)", "proveedores", 182),
        ("Procedencias del período (por MP entregada)", "procedencias", 120),
    ):
        filas = d.get(clave) or []
        if not filas:
            continue
        total = sum(x["kg"] for x in filas) or 1
        story.append(Spacer(1, 2 * mm))
        story.extend(seccion(titulo))
        story.append(BarrasH(ANCHO_UTIL, [{
            "etiqueta": corto_proveedor(x["nombre"]), "valor": x["kg"], "texto": fmt_kg(x["kg"]) + " kg",
            "nota": f"{x['kg'] / total * 100:.0f} %", "color": FOREST_2,
        } for x in filas], ancho_etq=ancho_etq))

    pie = "Resumen de producción"
    doc.build(_secciones_juntas(story), onFirstPage=lambda c, dd: header_footer(c, dd, pie), onLaterPages=lambda c, dd: header_footer(c, dd, pie))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Excel de trazabilidad de una corrida
# ---------------------------------------------------------------------------
_VERDE = PatternFill("solid", fgColor="123524")
_CLARO = PatternFill("solid", fgColor="E7EFE9")
_GRIS = PatternFill("solid", fgColor="F3EDE0")
_LINEA = Border(bottom=Side(style="thin", color="E4DBC7"))
_KG = '#,##0'


def _cabecera(ws, fila, titulos):
    for j, t in enumerate(titulos, 1):
        c = ws.cell(row=fila, column=j, value=t)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), _VERDE
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[fila].height = 30


def _hoja_tanques(ws, nombre: str, corrida: dict, mediciones: list) -> None:
    """La hoja «Tanques»: título, cuatro cifras de resumen y la tabla con su fila de totales. Los totales y promedios son
    fórmulas (se recalculan si se corrige un tanque) y sus promedios cuentan los litros de cada tanque, igual que la página."""
    con_obs = any((m.get("observaciones") or "").strip() for m in mediciones)
    columnas = [("Tanque", 14), ("Litros", 14), ("Lotes", 40), ("Brix inicial", 13), ("Brix final", 13), ("Acidez", 12), ("pH", 10), ("Ratio", 11)]
    if con_obs:
        columnas.append(("Observaciones", 34))
    ultima = get_column_letter(1 + len(columnas))                       # la tabla empieza en B: la A queda de margen
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2
    for j, (_, ancho) in enumerate(columnas, 2):
        ws.column_dimensions[get_column_letter(j)].width = ancho

    lado = Side(style="thin", color="C9BFA8")
    borde = Border(left=lado, right=lado, top=lado, bottom=lado)
    centro = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def celda(ref, valor=None, *, tam=11, negrita=False, color="1F2A20", relleno=None, fmt=None, alinear=centro, con_borde=borde):
        c = ws[ref]
        c.value = valor
        c.font, c.alignment = Font(name="Aptos Narrow", size=tam, bold=negrita, color=color), alinear
        if relleno:
            c.fill = PatternFill("solid", fgColor=relleno)
        if fmt:
            c.number_format = fmt
        if con_borde:
            c.border = con_borde
        return c

    # título
    izquierda = Alignment(horizontal="left", vertical="center", indent=1)
    dia = str(corrida.get("fecha") or "")[:10]
    detalle = f"{nombre}   ·   {dia[8:10]}/{dia[5:7]}/{dia[:4]}" if len(dia) == 10 else nombre
    for fila, texto, tam, color, relleno, alto in ((2, "MEDICIÓN DE TANQUES", 16, "FFFFFF", "123524", 32), (3, detalle, 11, "123524", "E7EFE9", 21)):
        for j in range(2, 2 + len(columnas)):
            celda(f"{get_column_letter(j)}{fila}", tam=tam, negrita=True, color=color, relleno=relleno, alinear=izquierda, con_borde=None)
        ws[f"B{fila}"] = texto
        ws.merge_cells(f"B{fila}:{ultima}{fila}")
        ws.row_dimensions[fila].height = alto

    cab, r0 = 8, 9                                                      # encabezado y primera fila de la tabla
    fin = r0 + len(mediciones) - 1
    tot = fin + 1
    for j, (titulo, _) in enumerate(columnas, 2):
        celda(f"{get_column_letter(j)}{cab}", titulo, negrita=True, color="FFFFFF", relleno="123524")
    ws.row_dimensions[cab].height = 26

    for i, m in enumerate(mediciones):
        fila = r0 + i
        cebra = "F7F4EC" if i % 2 else None
        lotes = m.get("lotes") or []
        valores = [(m.get("tanque"), None), (_f(m.get("litros")), _KG), (" · ".join(str(x) for x in lotes) or "—", None),
                   (_f(m.get("brix_inicial")), "0.00"), (_f(m.get("brix_final")), "0.00"), (_f(m.get("acidez")), "0.000"),
                   (_f(m.get("ph")), "0.00"), (_f(m.get("ratio")), "0.00")]
        if con_obs:
            valores.append(((m.get("observaciones") or "").strip() or None, None))
        for j, (v, fmt) in enumerate(valores, 2):
            es_brix = j == 6                                             # el Brix final es el dato que manda: va resaltado
            celda(f"{get_column_letter(j)}{fila}", v, negrita=es_brix or j == 2, relleno="E2F0D9" if es_brix else cebra, fmt=fmt)
        ws.row_dimensions[fila].height = max(21, 15 * -(-len(lotes) // 5) + 6)

    # fila de totales
    rango = lambda c: f"{c}{r0}:{c}{fin}"
    # contando los litros (columna C); si a algún tanque con dato le faltan, la suma entre el número de tanques
    promedio = lambda c: (f'=IFERROR(IF(COUNTIFS({rango("C")},">0",{rango(c)},"<>")=COUNT({rango(c)}),'
                          f'SUMPRODUCT({rango("C")},{rango(c)})/SUMIFS({rango("C")},{rango(c)},"<>"),AVERAGE({rango(c)})),"")')
    totales = {"B": ("Total / prom.", None), "C": (f"=SUM({rango('C')})", _KG), "E": (promedio("E"), "0.00"), "F": (promedio("F"), "0.00"),
               "G": (promedio("G"), "0.000"), "H": (promedio("H"), "0.00"), "I": (f'=IFERROR(F{tot}/G{tot},"")', "0.00")}
    for j in range(2, 2 + len(columnas)):
        col = get_column_letter(j)
        v, fmt = totales.get(col, (None, None))
        celda(f"{col}{tot}", v, negrita=True, color="123524", relleno="DCE8DF", fmt=fmt)
    ws.row_dimensions[tot].height = 23

    # cifras de resumen, sobre la tabla
    tarjetas = (("B", "C", "Tanques", len(mediciones), "0"), ("D", "D", "Litros totales", f"=C{tot}", _KG),
                ("E", "F", "Brix final promedio", f"=F{tot}", "0.00"), ("G", "I", "Acidez promedio", f"=G{tot}", "0.000"))
    for desde, hasta, rotulo, valor, fmt in tarjetas:
        for fila, v, tam, color, formato in ((5, rotulo, 10, "5B6459", None), (6, valor, 20, "123524", fmt)):
            for j in range(column_index_from_string(desde), column_index_from_string(hasta) + 1):
                celda(f"{get_column_letter(j)}{fila}", tam=tam, negrita=fila == 6, color=color, relleno="F3EDE0", fmt=formato, con_borde=None)
                ws.cell(row=fila, column=j).border = Border(left=lado if j == column_index_from_string(desde) else None,
                                                            right=lado if j == column_index_from_string(hasta) else None,
                                                            top=lado if fila == 5 else None, bottom=lado if fila == 6 else None)
            ws[f"{desde}{fila}"] = v
            if desde != hasta:
                ws.merge_cells(f"{desde}{fila}:{hasta}{fila}")
    for fila, alto in ((1, 9), (4, 9), (5, 18), (6, 30), (7, 9)):
        ws.row_dimensions[fila].height = alto

    ws.freeze_panes = f"A{r0}"
    ws.print_title_rows = f"{cab}:{cab}"
    ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", 9
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True


def generar_trazabilidad_xlsx(corrida: dict, lotes: list, mediciones=None, paradas=None, productos=None) -> bytes:
    """Excel de una corrida: de dónde vino la fruta (lote por lote) y qué salió (resumen), más los productos, la medición de
    tanques y las paradas si la corrida las tiene."""
    nombre = corrida.get("nombre") or corrida.get("hoja") or "Corrida"
    wb = Workbook()
    ws = wb.active
    ws.title = (re.sub(r"[\\/*?:\[\]]", " ", str(corrida.get("hoja") or nombre)).strip() or "Corrida")[:31]      # la hoja se llama como en el Excel de planta: «14-diciembre-jcc my»
    import maracuya_ficha_xlsx as ficha
    ficha.escribir_ficha(ws, corrida, lotes, mediciones, brix_promedio_tanques(mediciones)[0])

    if productos:
        wq = wb.create_sheet("Productos")
        wq["A1"] = f"Productos de salida de {nombre}"
        wq["A1"].font = Font(bold=True, size=13, color="123524")
        _cabecera(wq, 3, ["Producto", "Tambores", "Peso del tambor (kg)", "Kg", "Litros", "Cuenta como PT", "Observaciones"])
        for i, p in enumerate(productos, 4):
            for j, (v, fmt) in enumerate([(p.get("producto"), None), (_f(p.get("tambores")), "0.##"), (_f(p.get("peso_tambor_kg")), _KG), (_f(p.get("pt_kg")), _KG),
                                          (_f(p.get("volumen_litros")), _KG), ("Sí" if p.get("cuenta_como_pt") else "No", None), (p.get("observaciones"), None)], 1):
                c = wq.cell(row=i, column=j, value=v)
                c.border = _LINEA
                if fmt:
                    c.number_format = fmt
        for col, ancho in zip("ABCDEFG", (52, 11, 20, 12, 11, 16, 30)):
            wq.column_dimensions[col].width = ancho
        wq.freeze_panes = "A4"

    if mediciones:
        _hoja_tanques(wb.create_sheet("Tanques"), nombre, corrida, mediciones)

    if paradas:
        from maracuya_paradas import TURNOS
        wp = wb.create_sheet("Paradas")
        wp["A1"] = f"Paradas de {nombre}"
        wp["A1"].font = Font(bold=True, size=13, color="123524")
        _cabecera(wp, 3, ["Inicio", "Fin", "Duración (min)", "Turno", "Área", "Tipo", "Equipo", "Falla", "Responsable", "Solución", "Recomendación"])
        for i, p in enumerate(sorted(paradas, key=lambda p: p.get("hora_inicio") or datetime.min), 4):
            valores = [p.get("hora_inicio"), p.get("hora_fin") or "En curso", p.get("duracion_minutos"), TURNOS.get(p.get("turno")) or p.get("turno"), p.get("area_proceso"),
                       p.get("tipo_parada"), p.get("equipo_afectado"), p.get("descripcion_falla"), p.get("responsable_solucion"),
                       p.get("solucion_obs"), p.get("recomendacion")]
            for j, v in enumerate(valores, 1):
                c = wp.cell(row=i, column=j, value=v)
                c.border = _LINEA
                c.alignment = Alignment(vertical="top", wrap_text=j >= 8)
                if j <= 2 and isinstance(v, datetime):
                    c.number_format = "dd/mm/yyyy hh:mm"
        for col, ancho in zip("ABCDEFGHIJK", (17, 17, 14, 9, 16, 18, 16, 46, 16, 40, 40)):
            wp.column_dimensions[col].width = ancho
        wp.freeze_panes = "A4"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
