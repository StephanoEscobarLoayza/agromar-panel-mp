"""La hoja de una corrida de maracuyá con el mismo formato que la hoja de planta («Trazabilidad My 2026.xlsx»):
fecha de proceso, barra verde con el título, tabla de lotes (con sus fórmulas), promedio ponderado de Brix, el resumen
(MP, horas, volumen, tambores, PT, rendimiento, masa de jugo…) y la tabla de densidades por Brix.

Lo que la app tiene entra como número; lo que se calcula entra como fórmula de Excel, para que la hoja se recalcule sola si
se corrige un dato (igual que la de planta)."""
from datetime import date, datetime

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FUENTE = "Aptos Narrow"
MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]
BRIX_DESCUENTO = 12.4            # el Brix de referencia de la columna «DESCUENTO %» (=1-O/12.4)
DENSIDAD_USUAL = 1.04332

# densidad aparente por Brix, la misma tabla de la hoja de planta (en la de planta el 11.4 trae 1.029, que es un error de
# digitación: aquí va 1.0429, a mitad de camino entre 11.3 y 11.5)
DENSIDADES = {
    10.0: 1.03709, 10.1: 1.0375, 10.2: 1.03791, 10.3: 1.03833, 10.4: 1.03874, 10.5: 1.03916, 10.6: 1.03957, 10.7: 1.03999, 10.8: 1.0404, 10.9: 1.04082,
    11.0: 1.04123, 11.1: 1.04165, 11.2: 1.04207, 11.3: 1.04248, 11.4: 1.0429, 11.5: 1.04332, 11.6: 1.04373, 11.7: 1.04415, 11.8: 1.04457, 11.9: 1.04499,
    12.0: 1.04541, 12.1: 1.04583, 12.2: 1.04625, 12.3: 1.04667, 12.4: 1.04709, 12.5: 1.0475, 12.6: 1.04793, 12.7: 1.04835, 12.8: 1.04877, 12.9: 1.04919,
    13.0: 1.04961, 13.1: 1.05003, 13.2: 1.05046, 13.3: 1.05088, 13.4: 1.0513, 13.5: 1.05172,
}

_ACC0 = '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-'
_ACC1 = '_-* #,##0.0_-;\\-* #,##0.0_-;_-* "-"??_-;_-@_-'
_ACC2 = '_-* #,##0.00_-;\\-* #,##0.00_-;_-* "-"??_-;_-@_-'
_FINA = Side(style="thin")
_VERDE = PatternFill("solid", fgColor="00FF00")
_BRIX = PatternFill("solid", fgColor="92D050")
_DESC = PatternFill("solid", fgColor="FFC000")
_TENUE = PatternFill("solid", fgColor="EEECE1")


def densidad_para(brix):
    """La densidad que le toca a un Brix, según la tabla de la hoja de planta (se redondea a un decimal); None si no está en la tabla."""
    if brix is None:
        return None
    return DENSIDADES.get(round(float(brix), 1))


def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _dia(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def _poner(ws, ref, valor=None, *, negrita=False, tam=11, fmt=None, relleno=None, bordes="", alinear=None, ajustar=False, fuente=None, cursiva=False):
    c = ws[ref]
    if valor is not None:
        c.value = valor
    c.font = Font(name=fuente or FUENTE, size=tam, bold=negrita, italic=cursiva)
    if fmt:
        c.number_format = fmt
    if relleno:
        c.fill = relleno
    if bordes:
        c.border = Border(left=_FINA if "l" in bordes else None, right=_FINA if "r" in bordes else None,
                          top=_FINA if "t" in bordes else None, bottom=_FINA if "b" in bordes else None)
    if alinear or ajustar:
        c.alignment = Alignment(horizontal=alinear, vertical="center", wrap_text=ajustar or None)
    return c


def escribir_ficha(ws, corrida: dict, lotes: list, mediciones=None, brix_tanques=None) -> None:
    """Dibuja la hoja de UNA corrida en `ws`. `brix_tanques` = el Brix promedio de los tanques (si no hay, el promedio ponderado de la línea)."""
    mediciones = mediciones or []
    fecha = _dia(corrida.get("fecha"))
    tipo = (corrida.get("tipo_proceso") or "").upper()
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    for col, ancho in zip("ABCDEFGHIJKLMNOPQRS", (3, 13, 9, 8, 10, 10.6, 14, 16, 41, 14.4, 11, 12.4, 14.1, 12, 15.9, 14.9, 11.5, 12.5, 11.1)):
        ws.column_dimensions[col].width = ancho

    # ---- fecha de proceso y barra del título
    ws.merge_cells("B2:C2")
    _poner(ws, "B2", "FECHA DE PROCESO:", negrita=True, tam=12, alinear="center")
    _poner(ws, "D2", fecha, negrita=True, fmt="d-mmm", alinear="left")
    titulo = f"MARACUYA  {fecha.day:02d} {MESES[fecha.month - 1]}" if fecha else "MARACUYA"
    for col in range(2, 20):
        _poner(ws, f"{get_column_letter(col)}4", titulo if col == 2 else None, negrita=True, relleno=_VERDE,
               bordes="t" + ("l" if col == 2 else "") + ("r" if col == 19 else "") + "b", alinear="left")

    # ---- tabla de lotes
    cab = ["proceso", "Lote", "GRP", "Fecha de \nIngreso", "f proceso", "Procedencia", "", "Proveedor", "Peso Neto ", "# de mallas", "peso promedio ",
           "peso con descuento", "Brix Calidad recepcion", "Brix Producción linea", f"% de Descuento por brix  a {BRIX_DESCUENTO}.°B",
           "kg descuento", "DESCUENTO %", "precio "]
    ws.row_dimensions[5].height = 30
    for k, t in enumerate(cab):
        col = get_column_letter(2 + k)
        chico = col in ("K", "L", "M", "N", "O", "P", "Q", "R")
        _poner(ws, f"{col}5", t or None, negrita=True, tam=9 if chico else 11, bordes="lrtb", alinear="center", ajustar=chico or col == "E")
    r0 = 6
    for i, l in enumerate(lotes):
        r = r0 + i
        neto, dscto, con = _num(l.get("peso_neto_kg")), _num(l.get("kg_dscto")), _num(l.get("peso_con_dscto_kg"))
        pct = (dscto / neto) if (neto and dscto is not None) else ((neto - con) / neto if (neto and con is not None and neto >= con) else None)
        ws.row_dimensions[r].height = 15.75
        _poner(ws, f"B{r}", f"{tipo} MY" if tipo else None, tam=10, bordes="lrtb", alinear="center")
        _poner(ws, f"C{r}", l.get("lote_numero"), bordes="lrtb", alinear="center")
        _poner(ws, f"D{r}", l.get("grp"), bordes="lrtb", alinear="center")
        _poner(ws, f"E{r}", _dia(l.get("fecha_ingreso")), fmt="d-mmm", bordes="lrtb", alinear="center")
        _poner(ws, f"F{r}", fecha, fmt="d-mmm", bordes="lrtb", alinear="center")
        _poner(ws, f"G{r}", l.get("procedencia"), bordes="lrtb", alinear="center")
        _poner(ws, f"H{r}", l.get("distrito"), bordes="lrtb", alinear="center")
        _poner(ws, f"I{r}", l.get("proveedor"), tam=10, bordes="lrtb", alinear="left")
        _poner(ws, f"J{r}", neto, fmt=_ACC2, bordes="lrtb")
        _poner(ws, f"K{r}", l.get("mallas"), bordes="lrtb", alinear="center")
        _poner(ws, f"L{r}", f'=IF(OR(K{r}="",K{r}=0),"",J{r}/K{r})', fmt="0.00", bordes="lrb", alinear="center")
        _poner(ws, f"M{r}", f"=+J{r}-P{r}*J{r}", negrita=True, fmt=_ACC2, bordes="lrb", alinear="right")
        _poner(ws, f"N{r}", _num(l.get("brix_recepcion")), negrita=True, fmt="0.00", relleno=_BRIX, bordes="lrb", alinear="center", fuente="Arial")
        _poner(ws, f"O{r}", _num(l.get("brix_linea")), negrita=True, fmt="0.00", relleno=_BRIX, bordes="lrb", alinear="center", fuente="Arial")
        _poner(ws, f"P{r}", round(pct, 6) if pct is not None else 0, negrita=True, tam=10, fmt="0.0%", relleno=_DESC, bordes="lrb", alinear="center")
        _poner(ws, f"Q{r}", f"=+J{r}-M{r}", negrita=True, tam=10, fmt=_ACC2, relleno=_DESC, bordes="lrb", alinear="center")
        _poner(ws, f"R{r}", f'=IF(O{r}="","",1-O{r}/{BRIX_DESCUENTO})', negrita=True, tam=12, fmt="0.0%", bordes="lrb")
        _poner(ws, f"S{r}", _num(l.get("precio")), fmt="0.00", bordes="lrtb", alinear="center")
    n = len(lotes)
    ult = r0 + n - 1
    t = r0 + n                                   # fila de totales
    rango = lambda c: f"{c}{r0}:{c}{ult}"
    if n:
        _poner(ws, f"J{t}", f"=SUM({rango('J')})", negrita=True, tam=12, fmt=_ACC2, bordes="lrb", alinear="right")
        _poner(ws, f"M{t}", f"=SUM({rango('M')})", negrita=True, tam=12, fmt=_ACC2, bordes="lrb", alinear="right")
        _poner(ws, f"N{t}", f"=AVERAGE({rango('N')})", negrita=True, tam=12, fmt=_ACC1, bordes="lrb", alinear="right")
        _poner(ws, f"O{t}", f"=AVERAGE({rango('O')})", negrita=True, tam=12, fmt=_ACC1, bordes="lrb", alinear="right")
        _poner(ws, f"Q{t}", f"=SUM({rango('Q')})", negrita=True, tam=12, fmt=_ACC2, bordes="lrb", alinear="right")
        if any(_num(l.get("precio")) for l in lotes):
            _poner(ws, f"S{t}", f"=AVERAGE({rango('S')})", negrita=True, tam=12, fmt="0.00", bordes="lrb", alinear="center")
    ws.row_dimensions[t + 1].height = 18
    _poner(ws, f"J{t + 1}", "promedio ponderado de brix proceso ", negrita=True, bordes="ltb", alinear="left")
    for c in "KLMN":
        _poner(ws, f"{c}{t + 1}", None, bordes="tb")
    if n:
        _poner(ws, f"O{t + 1}", f"=+SUMPRODUCT({rango('J')},{rango('O')})/SUM({rango('J')})", negrita=True, tam=12, fmt=_ACC2, bordes="lrtb")

    # ---- resumen
    s = t + 5
    mp_f, hr, mph, vol, tam_, peso_t, pt, rend, brix, dens, masa, rjs, sem, cas, cs, suma, gnc = range(s, s + 17)
    ratio = s + 18                                # una fila en blanco antes del ratio, como en la hoja de planta
    litros = _num(corrida.get("volumen_litros")) or (sum(_num(m.get("litros")) or 0 for m in mediciones) or None)
    tambores, peso_tambor, pt_kg = corrida.get("tambores"), _num(corrida.get("peso_tambor_kg")), _num(corrida.get("pt_kg"))
    tiene_brix = brix_tanques is not None
    brix_valor = round(brix_tanques, 2) if tiene_brix else (_num(corrida.get("brix_tk")) or None)
    brix_celda = brix_valor if brix_valor is not None else (f"=O{t + 1}" if n else None)
    dens_valor = _num(corrida.get("densidad")) or densidad_para(brix_valor) or DENSIDAD_USUAL

    def et(fila, texto):
        _poner(ws, f"B{fila}", texto, negrita=True)

    et(mp_f, "MP kg");                                _poner(ws, f"G{mp_f}", f"=+M{t}" if n else _num(corrida.get("mp_kg")), negrita=True, fmt=_ACC1)
    et(hr, "HR pulpeado");                            _poner(ws, f"G{hr}", _num(corrida.get("horas_pulpeado")), negrita=True, fmt="0.##", alinear="right")
    et(mph, "MP kg/hr");                              _poner(ws, f"G{mph}", f'=IF(OR(G{hr}="",G{hr}=0),"",G{mp_f}/G{hr})', negrita=True, fmt=_ACC1)
    et(vol, "Volumen  litros");                       _poner(ws, f"G{vol}", litros, fmt=_ACC1)
    _poner(ws, f"H{vol}", f'=IF(OR(G{vol}="",J{t}=0),"",G{vol}/J{t})', negrita=True, fmt="0%", relleno=_TENUE)
    et(tam_, "Tambores und");                         _poner(ws, f"G{tam_}", tambores, negrita=True, fmt=_ACC0)
    et(peso_t, "Peso Neto del tambor kg");            _poner(ws, f"G{peso_t}", peso_tambor, negrita=True, fmt=_ACC0)
    coincide = tambores and peso_tambor and (pt_kg is None or abs(tambores * peso_tambor - pt_kg) <= 1)
    et(pt, "PT  kg");                                 _poner(ws, f"G{pt}", f"=+G{tam_}*G{peso_t}" if coincide else pt_kg, negrita=True, fmt=_ACC0)
    _poner(ws, f"H{pt}", "sin dscto", negrita=True)
    et(rend, "Rendimiento ")
    _poner(ws, f"G{rend}", f'=IF(OR(G{pt}="",G{pt}=0,M{t}=0),"",G{pt}/M{t})', negrita=True, fmt="0.0%", alinear="right")
    _poner(ws, f"H{rend}", f'=IF(OR(G{pt}="",G{pt}=0,J{t}=0),"",G{pt}/J{t})', negrita=True, fmt="0.0%", alinear="right", relleno=_TENUE)
    et(brix, "Brix Promedio TK");                     _poner(ws, f"G{brix}", brix_celda, negrita=True, fmt="0.00")
    et(dens, "Densidad Aparante kg/l");               _poner(ws, f"G{dens}", dens_valor, negrita=True, fmt="0.00000")
    et(masa, "Masa del Jugo Simple kg");              _poner(ws, f"G{masa}", f'=IF(G{vol}="","",G{vol}*G{dens})', negrita=True, fmt=_ACC1)
    et(rjs, "Rendimiento de Jugo Simple Tanques")
    _poner(ws, f"G{rjs}", f'=IF(OR(G{masa}="",G{mp_f}=0),"",G{masa}/G{mp_f})', negrita=True, fmt="0.0%", alinear="right")
    _poner(ws, f"H{rjs}", f'=IF(OR(G{masa}="",J{t}=0),"",G{masa}/J{t})', negrita=True, fmt="0.0%", alinear="right", relleno=_TENUE)
    for fila, txt, clave in ((sem, "Semilla ", "semilla_kg"), (cas, "Cascara ", "cascara_kg")):
        et(fila, txt)
        _poner(ws, f"F{fila}", _num(corrida.get(clave)), fmt=_ACC0)
        _poner(ws, f"G{fila}", f'=IF(F{fila}="","",F{fila}/G{mp_f})', negrita=True, fmt="0.0%", alinear="right")
        _poner(ws, f"H{fila}", f'=IF(OR(F{fila}="",J{t}=0),"",F{fila}/J{t})', negrita=True, fmt="0.0%", alinear="right", relleno=_TENUE)
    et(cs, "Cascara /Semilla")
    _poner(ws, f"H{cs}", f'=IF(OR(J{t}=0,AND(F{sem}="",F{cas}="")),"",1-SUM(H{rjs}:H{cas}))', negrita=True, fmt="0.0%", alinear="right")
    _poner(ws, f"I{cs}", f'=IF(H{cs}="","",+H{cs}*J{t})', negrita=True, fmt=_ACC0, alinear="left")
    et(suma, "Suma de materia prima ")
    et(gnc, "Consumo de GNC m3")
    et(ratio, "Ratio")
    ws.row_dimensions[ratio - 1].height = 27.75
    _poner(ws, f"E{ratio}", "kg/m³", negrita=True)
    _poner(ws, f"G{ratio}", f'=IF(OR(G{pt}="",G{pt}=0,G{masa}=""),"",G{masa}/G{pt})', negrita=True, fmt="0.00")

    # ---- tabla de densidades por Brix (al lado del resumen, como en la hoja de planta)
    for par in range(4):
        _poner(ws, f"{get_column_letter(10 + 2 * par)}{tam_}", "brix", negrita=True, alinear="right", bordes="t" + ("l" if par == 0 else ""))
        _poner(ws, f"{get_column_letter(11 + 2 * par)}{tam_}", "densidad", negrita=True, bordes="t" + ("r" if par == 3 else ""))
    claves = sorted(DENSIDADES)
    for k, b in enumerate(claves):
        par, fila = divmod(k, 10)
        cb, cd = get_column_letter(10 + 2 * par), get_column_letter(11 + 2 * par)
        _poner(ws, f"{cb}{peso_t + fila}", b, negrita=True, fmt=_ACC2, bordes="l" if par == 0 else "")
        _poner(ws, f"{cd}{peso_t + fila}", DENSIDADES[b], negrita=True, fmt="0.00000", bordes="r" if par == 3 else "")
