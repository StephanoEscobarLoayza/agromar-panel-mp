"""Arma el .xlsx de "Trazabilidad" de UNA corrida, con el mismo formato que la
hoja de planta: encabezado de fechas, barra de título, tabla de lotes de MP,
bloque de resumen (MP kg, rendimiento, masa de jugo simple, ratio...) y los
dos cuadros de stock por lote (saldos de esta corrida + lotes completos que
siguen en piso).

Los datos que la app tiene entran como números; TODO lo que se calcula entra
como fórmula de Excel (referencias a celdas), para que si el usuario corrige un
dato de entrada -por ejemplo el % de descuento a brix que le pasa su jefe- o
llena a mano un campo que la app no guarda, la hoja recalcule sola, igual que
la de planta. Lo que no está en la app (GRP, N° Guía, % descuento a brix,
cáscara / semilla, GNC) sale en blanco para llenarlo a mano al cierre."""
import re
import unicodedata
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HR_PULPEADO = 9.5            # fijo al generar el Excel (confirmado por planta) - la celda se ve "10" (formato sin decimales) pero MP kg/hr calcula con el 9.5 real
DENSIDAD_APARENTE = 1.04332  # kg/l - suele ser siempre este valor

_MESES = ["ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO", "JULIO",
          "AGOSTO", "SETIEMBRE", "OCTUBRE", "NOVIEMBRE", "DICIEMBRE"]

_TITULO_FILL = PatternFill("solid", fgColor="F6C244")
_HEAD_FILL = PatternFill("solid", fgColor="CFE2C1")
_TOTAL_FILL = PatternFill("solid", fgColor="EFEFEF")
_SEC_FILL = PatternFill("solid", fgColor="DCE6F1")
_SALDO_FILL = PatternFill("solid", fgColor="FFC000")   # sombreado de los lotes que quedan con saldo (como lo marca planta a mano)
_BOLD = Font(bold=True)
_HEAD_FONT = Font(bold=True, size=9)
_NOTA_FONT = Font(italic=True, size=9, color="6B6B6B")
_THIN = Side("thin", color="9BB08C")
_BORDE = Border(_THIN, _THIN, _THIN, _THIN)
_CENTRO = Alignment(horizontal="center", vertical="center", wrap_text=True)
_FMT_KG = "#,##0"  # sin decimales (criterio de la planta) - es solo formato de vista, las formulas siguen usando el valor real de la celda
_FMT_BRIX = "0.00"
_FMT_PCT = "0.0%"
_FMT_PCT2 = "0.00%"  # Volumen/Rendimiento/Rendimiento de Jugo Simple, a 2 decimales
_FMT_FECHA = "DD/MM/YYYY"
_FMT_FECHAHORA = "DD/MM/YYYY HH:MM"

C0 = 2  # la tabla arranca en la columna B


def L(k):
    """Letra de columna para el campo k de la tabla (0 = B)."""
    return get_column_letter(C0 + k)


def _f(v):
    """Decimal/None -> float/None, y datetime con zona -> sin zona (Excel)."""
    if v is None:
        return None
    if isinstance(v, datetime) and v.tzinfo is not None:
        v = v.replace(tzinfo=None)
    if isinstance(v, (datetime, date)):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def _dia_mes_del_nombre(nombre):
    """(día, mes) si el nombre de la corrida empieza con una fecha como «17-Octubre JCC»; si no, None."""
    m = re.match(r"\s*(\d{1,2})\s*[-/ ]\s*([^\W\d_]+)", nombre or "")
    if not m:
        return None
    mes = "".join(c for c in unicodedata.normalize("NFD", m.group(2).upper()) if unicodedata.category(c) != "Mn")
    mes = {"SEPTIEMBRE": "SETIEMBRE"}.get(mes, mes)
    dia = int(m.group(1))
    if mes not in _MESES or not 1 <= dia <= 31:
        return None
    return dia, _MESES.index(mes) + 1


def _etiqueta_derivado(proveedor):
    """Un lote derivado es PRE CC, salvo que su proveedor empiece por "REPROCESO" (jugo que se vuelve a procesar)."""
    return "REPROCESO" if str(proveedor or "").strip().upper().startswith("REPROCESO") else "PRE CC"


def _lote_txt(numero, proveedor=None):
    """Un lote "derivado" (kg que salió de una corrida PRE CC, disponible
    para reusar como MMPP) se guarda con el número real en negativo, para no
    chocar con el lote de verdad - pero nunca se muestra así en la hoja:
    mismo número que el lote real, con "PRE CC" (o "REPROCESO") al lado."""
    if numero is None:
        return None
    return f"{abs(numero)} {_etiqueta_derivado(proveedor)}" if numero < 0 else numero


def _es_pt(producto: dict) -> bool:
    """Si esta fila cuenta como PT real - marca a mano por fila
    (`corrida_productos.cuenta_como_pt`), no se adivina por el nombre. Un
    insumo de "entrada" (reposición para subir Brix, etc.) nunca cuenta."""
    if producto.get("tipo", "salida") == "entrada":
        return False
    return producto.get("cuenta_como_pt", True) is not False


def _aplica_descuento(producto: dict) -> bool:
    """Solo aplica a filas "entrada". Mismo campo (cuenta_como_pt) que en
    "salida" significa "¿cuenta como PT?", aquí significa "¿se resta del
    total de la corrida?" - un insumo de entrada no siempre debe descontarse
    (ej. uno puesto solo para ajustar Brix/Ratio). Mismo criterio que
    reporte_corrida.py."""
    if producto.get("tipo", "salida") != "entrada":
        return False
    return producto.get("cuenta_como_pt", True) is not False


def _set(ws, celda, valor, *, fmt=None, bold=False, fill=None, borde=False, centro=False):
    c = ws[celda] if isinstance(celda, str) else celda
    c.value = valor
    if fmt and valor is not None and valor != "":
        c.number_format = fmt
    if bold:
        c.font = _BOLD
    if fill:
        c.fill = fill
    if borde:
        c.border = _BORDE
    if centro:
        c.alignment = _CENTRO
    return c


def _cuadro_stock(ws, fila0, titulo, filas, nota=None, con_saldo_anterior=False, resaltar=False):
    """Dibuja un cuadrito de stock por lote (Lote / Peso Neto / Peso procesado /
    Peso saldo / Bines saldo / Bines totales + TOTAL) empezando en la col H.
    Devuelve la última fila usada. `filas` = lista de dicts de v_saldo_lotes.
    `nota`, si se pasa, va en una fila aparte entre el título y el encabezado
    (ej. aclarar que Peso Neto/Procesado acá es acumulado de todas las
    corridas, no solo de esta - a diferencia de la tabla de insumos de
    arriba, donde esos mismos nombres de columna son solo de esta corrida).
    Con `con_saldo_anterior` se agrega la columna «Saldo anterior» (lo que le
    quedaba al lote al empezar esta corrida): Peso Neto sigue siendo el peso con
    que ingresó el lote, Peso procesado es solo de esta corrida y
    Peso saldo = Saldo anterior - Peso procesado."""
    h = 8  # col H
    _set(ws, ws.cell(row=fila0, column=h), titulo, bold=True, fill=_SEC_FILL)
    fila_hdr = fila0 + 1
    if nota:
        c = _set(ws, ws.cell(row=fila_hdr, column=h), nota)
        c.font = _NOTA_FONT
        fila_hdr += 1
    hdr = ["Lote", "Peso Neto"] + (["Saldo anterior"] if con_saldo_anterior else []) + ["Peso procesado", "Peso saldo", "Bines saldo", "Bines totales"]
    for k, nom in enumerate(hdr):
        c = _set(ws, ws.cell(row=fila_hdr, column=h + k), nom, fill=_HEAD_FILL, borde=True, centro=True)
        c.font = _HEAD_FONT
    fila0 = fila_hdr - 1
    n = len(hdr)
    if not filas:
        _set(ws, ws.cell(row=fila0 + 2, column=h), "Sin lotes.", borde=True)
        for k in range(1, n):
            ws.cell(row=fila0 + 2, column=h + k).border = _BORDE
        return fila0 + 2
    # posición de cada columna dentro del cuadro
    c_neto, c_ini = 1, (2 if con_saldo_anterior else None)
    c_proc = 3 if con_saldo_anterior else 2
    c_saldo, c_bsaldo, c_btot = c_proc + 1, c_proc + 2, c_proc + 3
    L_ = lambda k: get_column_letter(h + k)
    i = 0
    for i, s in enumerate(filas, start=1):
        rr = fila0 + 1 + i
        _set(ws, ws.cell(row=rr, column=h), _lote_txt(s.get("numero"), s.get("proveedor")), borde=True)
        _set(ws, ws.cell(row=rr, column=h + c_neto), _f(s.get("peso_neto_kg")), fmt=_FMT_KG, borde=True)
        if con_saldo_anterior:
            _set(ws, ws.cell(row=rr, column=h + c_ini), _f(s.get("saldo_inicial_kg")), fmt=_FMT_KG, borde=True)
        _set(ws, ws.cell(row=rr, column=h + c_proc), _f(s.get("kg_consumidos")), fmt=_FMT_KG, borde=True)
        base = L_(c_ini) if con_saldo_anterior else L_(c_neto)       # de dónde se resta lo procesado
        _set(ws, ws.cell(row=rr, column=h + c_saldo), f"={base}{rr}-{L_(c_proc)}{rr}", fmt=_FMT_KG, borde=True)
        _set(ws, ws.cell(row=rr, column=h + c_bsaldo), _f(s.get("bines_saldo")), borde=True, centro=True)
        _set(ws, ws.cell(row=rr, column=h + c_btot), _f(s.get("bines_totales")), borde=True, centro=True)
        if resaltar and (_f(s.get("kg_saldo")) or 0) > 0.01:      # el lote queda con saldo: fila sombreada, igual que en la tabla de arriba
            for k in range(n):
                ws.cell(row=rr, column=h + k).fill = _SALDO_FILL
    tr = fila0 + 2 + i
    _set(ws, ws.cell(row=tr, column=h + c_proc), "TOTAL", bold=True, fill=_TOTAL_FILL, borde=True)
    _set(ws, ws.cell(row=tr, column=h + c_saldo), f"=SUM({L_(c_saldo)}{fila0 + 2}:{L_(c_saldo)}{tr - 1})",
         fmt=_FMT_KG, bold=True, fill=_TOTAL_FILL, borde=True)
    for k in range(n):
        if k not in (c_proc, c_saldo):
            ws.cell(row=tr, column=h + k).fill = _TOTAL_FILL
            ws.cell(row=tr, column=h + k).border = _BORDE
    return tr


def _cuadro_insumos_entrada(ws, fila0, insumos):
    """Cuadrito con el detalle de lo que entró a la corrida desde afuera
    (reposición para subir Brix, etc.) - solo los que tienen el check de
    "descontar del total" activado se restan del PT bruto en el resumen
    (marcados "(no resta del total)" en Detalle los que no). Mismo layout
    que _cuadro_stock, en col H. `insumos` = filas de corrida_productos
    con tipo='entrada'."""
    h = 8  # col H
    _set(ws, ws.cell(row=fila0, column=h), "Insumos de entrada", bold=True, fill=_SEC_FILL)
    hdr = ["Insumo", "Tambores", "Peso/tambor", "Kg", "Detalle"]
    for k, nom in enumerate(hdr):
        c = _set(ws, ws.cell(row=fila0 + 1, column=h + k), nom, fill=_HEAD_FILL, borde=True, centro=True)
        c.font = _HEAD_FONT
    if not insumos:
        _set(ws, ws.cell(row=fila0 + 2, column=h), "Ninguno registrado.", borde=True)
        for k in range(1, 5):
            ws.cell(row=fila0 + 2, column=h + k).border = _BORDE
        return fila0 + 2
    i = 0
    for i, p in enumerate(insumos, start=1):
        rr = fila0 + 1 + i
        _set(ws, ws.cell(row=rr, column=h), p.get("producto") or "—", borde=True)
        _set(ws, ws.cell(row=rr, column=h + 1), _f(p.get("tambores")), borde=True, centro=True)
        _set(ws, ws.cell(row=rr, column=h + 2), _f(p.get("peso_neto_tambor_kg")), fmt=_FMT_KG, borde=True)
        _set(ws, ws.cell(row=rr, column=h + 3), _f(p.get("pt_kg")), fmt=_FMT_KG, borde=True)
        detalle = p.get("observaciones") or "—"
        if not _aplica_descuento(p):
            detalle = "(no resta del total) " + (p.get("observaciones") or "")
        c = _set(ws, ws.cell(row=rr, column=h + 4), detalle, borde=True)
        c.alignment = Alignment(wrap_text=True, vertical="center")
    tr = fila0 + 2 + i
    _set(ws, ws.cell(row=tr, column=h + 2), "TOTAL", bold=True, fill=_TOTAL_FILL, borde=True)
    _set(ws, ws.cell(row=tr, column=h + 3), f"=SUM(K{fila0 + 2}:K{tr - 1})",
         fmt=_FMT_KG, bold=True, fill=_TOTAL_FILL, borde=True)
    for k in (0, 1, 4):
        ws.cell(row=tr, column=h + k).fill = _TOTAL_FILL
        ws.cell(row=tr, column=h + k).border = _BORDE
    return tr


def _es_reproceso(lo):
    """Fila de consumo de un lote derivado de REPROCESO (jugo que se vuelve a procesar): no es materia prima nueva."""
    return (lo.get("lote_numero") or 0) < 0 and _etiqueta_derivado(lo.get("proveedor")) == "REPROCESO"


def _cuadro_reproceso(ws, fila0, filas):
    """Cuadrito informativo con el jugo de REPROCESO que se echó a la corrida (p. ej. cilindros observados de otra
    campaña). No va en la tabla de lotes ni se suma al Peso Neto, la MP ni el rendimiento: solo se informa. Col H.
    `filas` = filas de consumo (asignaciones) de esos lotes. Devuelve la última fila usada."""
    h = 8  # col H
    _set(ws, ws.cell(row=fila0, column=h), "Reproceso (informativo)", bold=True, fill=_SEC_FILL)
    c = _set(ws, ws.cell(row=fila0 + 1, column=h), "Kg de cada lote de reproceso que se volvieron a procesar en esta corrida. No están sumados en el Peso Neto, la MP ni el rendimiento de esta hoja.")
    c.font = _NOTA_FONT
    for k, nom in enumerate(["Lote", "Descripción", "Kg reprocesados"]):
        c = _set(ws, ws.cell(row=fila0 + 2, column=h + k), nom, fill=_HEAD_FILL, borde=True, centro=True)
        c.font = _HEAD_FONT
    i = 0
    for i, lo in enumerate(filas, start=1):
        rr = fila0 + 2 + i
        _set(ws, ws.cell(row=rr, column=h), _lote_txt(lo.get("lote_numero"), lo.get("proveedor")), borde=True)
        _set(ws, ws.cell(row=rr, column=h + 1), lo.get("proveedor") or "", borde=True)
        _set(ws, ws.cell(row=rr, column=h + 2), _f(lo.get("kg_asignados")), fmt=_FMT_KG, borde=True)
    tr = fila0 + 3 + i
    _set(ws, ws.cell(row=tr, column=h + 1), "TOTAL REPROCESADO", bold=True, fill=_TOTAL_FILL, borde=True)
    _set(ws, ws.cell(row=tr, column=h + 2), f"=SUM({get_column_letter(h + 2)}{fila0 + 3}:{get_column_letter(h + 2)}{tr - 1})",
         fmt=_FMT_KG, bold=True, fill=_TOTAL_FILL, borde=True)
    ws.cell(row=tr, column=h).fill = _TOTAL_FILL
    ws.cell(row=tr, column=h).border = _BORDE
    return tr


def _escribir_hoja(ws, corrida, lotes, productos, mediciones, stock=None, con_stock_final=True, hoja_final=None):
    """Dibuja UNA corrida en la hoja `ws`.
    corrida: fila de v_cuadre_corridas + corridas. lotes: una fila por
    asignación (join a lotes + v_saldo_lotes). productos: corrida_productos.
    mediciones: mediciones_tanque. stock: lotes de v_saldo_lotes con saldo
    disponible (EN PROCESO / EN ESPERA) - se parte en los que tocó esta corrida
    y los demás.
    Con `con_stock_final=False` (hojas que no son la última de un libro con varias
    corridas) no se dibujan los cuadros de stock: en su lugar queda una nota que
    indica en qué hoja (`hoja_final`) está el stock con el que termina el grupo."""
    stock = stock or []
    # el reproceso (jugo que se vuelve a procesar) no va en la tabla de lotes ni cuenta en la MP: se informa en un cuadro aparte
    reproceso = [lo for lo in lotes if _es_reproceso(lo)]
    lotes = [lo for lo in lotes if not _es_reproceso(lo)]
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    fi = _f(corrida.get("fecha_inicio"))
    ff = _f(corrida.get("fecha_final"))
    proceso = corrida.get("tipo_proceso") or ""
    if isinstance(fi, datetime):
        # el día y el mes del título siguen al nombre de la corrida («17-Octubre JCC»): una corrida que empezó
        # un día y terminó al siguiente se llama por el día en que terminó. Si el nombre no trae fecha, se usa la de inicio.
        dia, mes = _dia_mes_del_nombre(corrida.get("nombre")) or (fi.day, fi.month)
        titulo = f"NARANJA {dia:02d} DE {_MESES[mes - 1]} {fi.year}  -  {proceso}".strip(" -")
    else:
        titulo = f"NARANJA  -  {proceso}".strip(" -")

    # ---------- encabezado de fechas ----------
    _set(ws, "B1", "FECHA PROCESO", bold=True)
    _set(ws, "D1", "INICIO", bold=True, centro=True)
    _set(ws, "E1", "FINAL", bold=True, centro=True)
    _set(ws, "B2", "Fecha / hora de proceso")
    _set(ws, "D2", fi, fmt=_FMT_FECHAHORA)
    _set(ws, "E2", ff, fmt=_FMT_FECHAHORA)
    _set(ws, "B3", "EXTRACCIÓN (Hr)", bold=True)   # se llenan a mano al cierre
    _set(ws, "B4", "ENVASADO (Hr)", bold=True)

    _set(ws, "B6", titulo, bold=True, fill=_TITULO_FILL)
    ws["B6"].font = Font(bold=True, size=12)
    ws.merge_cells(start_row=6, start_column=C0, end_row=6, end_column=C0 + 15)

    # ---------- tabla de lotes de MP (arranca en col B) ----------
    cols = [
        "Proceso", "Lote", "GRP", "N° Guía", "F. Ingreso", "F. Proceso",
        "Procedencia", "Proveedor", "Peso Neto", "Silo / Bines", "Peso con descuento",
        "Brix Calidad recepción", "Brix Producción línea", "% Descuento a brix 10.5°B",
        "Descuento", "kg descuento",
    ]
    HFILA = 7
    for k, nom in enumerate(cols):
        c = _set(ws, ws.cell(row=HFILA, column=C0 + k), nom, fill=_HEAD_FILL, borde=True, centro=True)
        c.font = _HEAD_FONT

    # letras de las columnas que se usan en fórmulas
    cPN, cPCD, cBRX, cPDTO, cKDTO = L(8), L(10), L(11), L(13), L(15)

    r = HFILA + 1
    hay_saldo = False
    for lo in lotes:
        con_saldo = (_f(lo.get("kg_saldo")) or 0) > 0.01      # el lote queda con saldo después de esta corrida
        hay_saldo = hay_saldo or con_saldo
        peso = _f(lo.get("kg_asignados"))   # None = kg pendiente -> celda en blanco
        brix = _f(lo.get("brix_recepcion"))
        alm = lo.get("tipo_almacen_origen")
        if alm == "SILO":
            silo_bines = "Silo"
        elif alm == "BINES":
            bc = lo.get("bines_consumidos")
            silo_bines = f"{bc} bines" if bc else "Bines"
        else:
            silo_bines = "—"
        # Peso con descuento = Peso Neto - (% descuento * Peso Neto)   [ = J-(O*J) ]
        # kg descuento       = % descuento * Peso Neto                 [ = O*J ]
        pcd = f'=IF({cPN}{r}="","",{cPN}{r}-({cPDTO}{r}*{cPN}{r}))'
        kdto = f'=IF(OR({cPN}{r}="",{cPDTO}{r}=""),"",{cPDTO}{r}*{cPN}{r})'
        pct_dto = lo.get("porcentaje_descuento")
        pct_dto = (float(pct_dto) / 100) if pct_dto is not None else None
        fila = [
            proceso,
            _lote_txt(lo.get("lote_numero"), lo.get("proveedor")),
            None,                              # GRP
            lo.get("guia"),                    # N° Guía
            _f(lo.get("fecha_ingreso")),
            _f(lo.get("fecha_proceso")),
            lo.get("procedencia") or "",
            lo.get("proveedor") or "",
            peso,                              # Peso Neto
            silo_bines,
            pcd,                               # Peso con descuento (fórmula)
            brix,                              # Brix Calidad recepción
            _f(lo.get("brix_produccion")),     # Brix Producción línea
            pct_dto,                           # % Descuento a brix 10.5°B (registrado al asignar, o en blanco para llenar a mano)
            None,                              # Descuento
            kdto,                              # kg descuento (fórmula)
        ]
        for k, v in enumerate(fila):
            c = _set(ws, ws.cell(row=r, column=C0 + k), v, borde=True)
            if k in (4, 5):
                c.number_format = _FMT_FECHA
            elif k in (8, 10, 14, 15):
                c.number_format = _FMT_KG
            elif k in (11, 12):
                c.number_format = _FMT_BRIX
            elif k == 13:
                c.number_format = _FMT_PCT
            if con_saldo:
                c.fill = _SALDO_FILL
        r += 1

    n_lotes = r - (HFILA + 1)
    prim, ult = HFILA + 1, r - 1

    # ---- fila de totales ----
    _set(ws, ws.cell(row=r, column=C0 + 7), "TOTAL", bold=True, fill=_TOTAL_FILL, borde=True)
    for k in (8, 10, 15):                    # Peso Neto, Peso con descuento, kg descuento
        letra = L(k)
        v = f"=SUM({letra}{prim}:{letra}{ult})" if n_lotes else 0
        _set(ws, ws.cell(row=r, column=C0 + k), v, fmt=_FMT_KG, bold=True, fill=_TOTAL_FILL, borde=True)
    for k in (9, 11, 12, 13, 14):
        ws.cell(row=r, column=C0 + k).fill = _TOTAL_FILL
        ws.cell(row=r, column=C0 + k).border = _BORDE
    pp = r + 1
    if hay_saldo:      # leyenda del sombreado, debajo del promedio
        ws.cell(row=pp + 1, column=C0).fill = _SALDO_FILL
        ws.cell(row=pp + 1, column=C0).border = _BORDE
        _set(ws, ws.cell(row=pp + 1, column=C0 + 1), "Lote sombreado: queda con saldo (sigue en stock) después de esta corrida.").font = _NOTA_FONT
    _set(ws, ws.cell(row=pp, column=C0 + 5), "Promedio ponderado de brix proceso", bold=True)
    if n_lotes:
        _set(ws, ws.cell(row=pp, column=C0 + 11),
             f'=IF(SUM({cPN}{prim}:{cPN}{ult})=0,"",'
             f'SUMPRODUCT({cPN}{prim}:{cPN}{ult},{cBRX}{prim}:{cBRX}{ult})/SUM({cPN}{prim}:{cPN}{ult}))',
             fmt=_FMT_BRIX, bold=True)

    # ---------- datos de entrada del bloque de resumen ----------
    # el PT real siempre resta los insumos de "entrada" (reposición para subir
    # Brix, etc.) del bruto que reportan las filas de "salida" - Calidad
    # registra el bruto tal cual se lo dan (ej. 78 cilindros), Producción no
    # los produjo todos ella. No hace falta restar a mano antes de cargarlo:
    # se registra el bruto en "salida" + cada insumo en "entrada", y el
    # Excel ya sale con el neto. Mismo criterio en reporte_corrida.py.
    prod_pt = [p for p in productos if _es_pt(p)]
    productos_entrada = [p for p in productos if p.get("tipo") == "entrada"]
    productos_entrada_desc = [p for p in productos_entrada if _aplica_descuento(p)]
    volumen_bruto = sum(_f(p.get("volumen_litros")) or 0.0 for p in prod_pt)
    tambores_bruto = sum(_f(p.get("tambores")) or 0 for p in prod_pt)
    peso_tambor = next((_f(p.get("peso_neto_tambor_kg")) for p in prod_pt if p.get("peso_neto_tambor_kg")), None)
    pt_kg_bruto = sum(_f(p.get("pt_kg")) or 0.0 for p in prod_pt)
    entrada_volumen = sum(_f(p.get("volumen_litros")) or 0.0 for p in productos_entrada_desc)
    entrada_tambores = sum(_f(p.get("tambores")) or 0 for p in productos_entrada_desc)
    entrada_kg = sum(_f(p.get("pt_kg")) or 0.0 for p in productos_entrada_desc)
    tambores = (tambores_bruto - entrada_tambores) or None
    pt_kg = (pt_kg_bruto - entrada_kg) or None

    # el litraje que se escribe a mano en "productos de salida" es un
    # estimado - si hay mediciones reales de tanque para esta corrida, esas
    # mandan (mismo criterio que ya se usa para el Brix/Acidez ponderado más
    # abajo): se suman los litros de cada tanque medido en vez de restar el
    # insumo de entrada del bruto tipeado.
    litros_medidos = sum(_f(m.get("litros")) or 0.0 for m in mediciones if m.get("litros") is not None)
    volumen = litros_medidos if litros_medidos > 0 else ((volumen_bruto - entrada_volumen) or None)

    peso_med = [(_f(m.get("litros")) or 0.0, _f(m["brix_final"]))
                for m in mediciones if m.get("brix_final") is not None]
    if peso_med and sum(w for w, _ in peso_med) > 0:
        brix_tk = sum(w * b for w, b in peso_med) / sum(w for w, _ in peso_med)
    elif peso_med:
        brix_tk = sum(b for _, b in peso_med) / len(peso_med)
    else:
        brix_tk = _f(corrida.get("brix_promedio_tk"))
    mp_fallback = _f(corrida.get("mp_kg_objetivo")) or _f(corrida.get("kg_asignados_total")) or 0.0

    # ---------- bloque de resumen (fórmulas) ----------
    SEC = r + 3
    _set(ws, ws.cell(row=SEC, column=2), "RESUMEN", bold=True, fill=_SEC_FILL)

    m0 = SEC + 1
    (rMP, rHR, rMPh, rVol, rTam, rPesoTam, rPT, rEntrada, rRend,
     rBrix, rDens, rMasa, rRJS, rSem, rCas, rCS, rGNC, rRatio) = range(m0, m0 + 18)
    NEG = {rMP, rPT, rRend, rRJS, rRatio}   # valores en negrita (los "titulares")

    def val(fila, etiqueta, valor, fmt=None):
        _set(ws, ws.cell(row=fila, column=2), etiqueta, bold=True)
        _set(ws, ws.cell(row=fila, column=4), valor, fmt=fmt, bold=(fila in NEG))

    total_col = L(10)  # Peso con descuento (total)
    val(rMP, "MP kg", (f"={total_col}{r}" if n_lotes else (round(mp_fallback, 2) or None)), _FMT_KG)
    val(rHR, "HR pulpeado", HR_PULPEADO, "0")
    val(rMPh, "MP kg/hr", f'=IF(D{rHR}=0,"",D{rMP}/D{rHR})', _FMT_KG)
    val(rVol, "Volumen  litros", round(volumen, 2) if volumen else None, _FMT_KG)
    _set(ws, ws.cell(row=rVol, column=5), f'=IF(OR(D{rVol}="",D{rMP}=0),"",D{rVol}/D{rMP})', fmt=_FMT_PCT2)
    val(rTam, "Tambores  und", tambores, "0.#")  # muestra el .5 solo si hay medio tambor
    val(rPesoTam, "Peso Neto del tambor  kg", peso_tambor, _FMT_KG)
    val(rPT, "PT  kg",
        (f"=D{rTam}*D{rPesoTam}" if (tambores and peso_tambor) else (round(pt_kg, 2) if pt_kg else None)),
        _FMT_KG)
    val(rEntrada, "Insumos de entrada  kg", round(entrada_kg, 2) if entrada_kg else None, _FMT_KG)
    val(rRend, "Rendimiento", f'=IF(OR(D{rPT}="",D{rMP}=0),"",D{rPT}/D{rMP})', _FMT_PCT2)
    val(rBrix, "Brix Promedio TK", round(brix_tk, 2) if brix_tk is not None else None, _FMT_BRIX)
    val(rDens, "Densidad Aparente  kg/l", DENSIDAD_APARENTE, "0.00000")
    val(rMasa, "Masa del Jugo Simple  kg", f'=IF(D{rVol}="","",D{rVol}*D{rDens})', _FMT_KG)
    val(rRJS, "Rendimiento de Jugo Simple Tanques", f'=IF(OR(D{rMasa}="",D{rMP}=0),"",D{rMasa}/D{rMP})', _FMT_PCT2)
    val(rSem, "Semilla", None, _FMT_KG)
    val(rCas, "Cáscara", None, _FMT_KG)
    val(rCS, "Cáscara / Semilla", f'=IF(OR(D{rCas}="",D{rSem}="",D{rSem}=0),"",D{rCas}/D{rSem})', _FMT_KG)
    val(rGNC, "Consumo de GNC  m³", None, _FMT_KG)
    val(rRatio, "Ratio  kg/m³", f'=IF(OR(D{rMasa}="",D{rPT}="",D{rPT}=0),"",D{rMasa}/D{rPT})', "0.000")

    # ---------- dos cuadros de stock por lote (a la derecha) ----------
    # arriba: lo que ESTA corrida no terminó (cualquier lote suyo con saldo);
    # abajo: los demás lotes completos que siguen en piso para el siguiente proceso.
    mis_lotes = {lo.get("lote_numero") for lo in lotes}
    vistos, parciales = set(), []
    for lo in lotes:
        n = lo.get("lote_numero")
        if n in vistos:
            continue
        # un lote regular sin saldo no aporta nada al siguiente proceso, así
        # que se omite - pero un lote derivado (PRE CC) se incluye siempre,
        # aunque ya esté en 0, para no dejar dudas sobre si se consumió del
        # todo o simplemente nunca se registró (ver _cuadro_stock más abajo).
        if (n or 0) >= 0 and (_f(lo.get("kg_saldo")) or 0) <= 0.01:
            continue
        vistos.add(n)
        parciales.append({
            "numero": n,
            "peso_neto_kg": lo.get("peso_neto_kg"),
            "saldo_inicial_kg": lo.get("saldo_inicial_kg"),
            "kg_consumidos": lo.get("kg_consumidos"),
            "kg_saldo": lo.get("kg_saldo"),
            "bines_saldo": lo.get("bines_saldo"),
            "bines_totales": lo.get("bines_totales"),
            "proveedor": lo.get("proveedor"),
        })
    # producto de PreCC (numero negativo) no es materia prima - va en su
    # propio cuadro, nunca mezclado con los lotes de MP de arriba (mismo
    # criterio que en Lotes y en el reporte de stock).
    # (el jugo de REPROCESO no es producto de PRE CC: ya figura en la tabla de lotes de la corrida y no va en este cuadro)
    pre_cc = [p for p in parciales if p["numero"] < 0 and _etiqueta_derivado(p.get("proveedor")) == "PRE CC"] + \
        [s for s in stock if (s.get("numero") or 0) < 0 and s.get("numero") not in mis_lotes and _etiqueta_derivado(s.get("proveedor")) == "PRE CC"]
    parciales = [p for p in parciales if p["numero"] >= 0]
    completos = [s for s in stock if s.get("numero") not in mis_lotes and (s.get("numero") or 0) >= 0]

    sec = bool(corrida.get("saldo_por_secuencia"))
    nota_saldo = ("Peso Neto = peso con que ingresó el lote; Saldo anterior = lo que le quedaba al empezar esta corrida; Peso procesado = lo que usó "
                  "esta corrida; Peso saldo = lo que queda (el stock con el que empieza la siguiente).") if sec else None
    nota_completos = "Lotes que esta corrida no usó: llegan y salen con el mismo saldo." if sec else None
    if con_stock_final:
        fin1 = _cuadro_stock(ws, SEC, "Stock inicial al siguiente proceso  —  saldos de esta corrida", parciales, nota=nota_saldo, con_saldo_anterior=sec, resaltar=True)
        fin2 = _cuadro_stock(ws, fin1 + 3, "Lotes completos que siguen en stock", completos, nota=nota_completos, con_saldo_anterior=sec)
        fin3 = fin2
        if pre_cc:
            fin3 = _cuadro_stock(
                ws, fin2 + 3, "Producto derivado de PRE CC", pre_cc,
                nota="Incluye los lotes derivados con saldo disponible y los que esta corrida dejó en cero. Peso Neto y Peso procesado son el acumulado de todas las corridas, no solo de esta.",
                resaltar=True,
            )
        fin_cuadros = _cuadro_insumos_entrada(ws, fin3 + 3, productos_entrada) if productos_entrada else fin3
        if reproceso:
            _cuadro_reproceso(ws, fin_cuadros + 3, reproceso)
    else:
        # hoja intermedia: sin cuadros de stock, para que el único cuadro final sea el de la última hoja
        nota = _set(ws, ws.cell(row=SEC, column=8), f"El stock final de los lotes (saldos) está en la hoja «{hoja_final}».")
        nota.font = _NOTA_FONT
        fin_cuadros = _cuadro_insumos_entrada(ws, SEC + 2, productos_entrada) if productos_entrada else None
        if reproceso:
            _cuadro_reproceso(ws, fin_cuadros + 3 if fin_cuadros else SEC + 2, reproceso)

    # ---------- anchos de columna ----------
    anchos = {1: 3, 2: 12, 3: 15, 4: 18, 5: 18, 6: 13, 7: 13, 8: 26, 9: 34, 10: 14,
              11: 12, 12: 24, 13: 12, 14: 12, 15: 14, 16: 11, 17: 13}
    for i, w in anchos.items():
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "B8"


def generar_trazabilidad_xlsx(corrida, lotes, productos, mediciones, stock=None) -> bytes:
    """Excel de UNA corrida (una hoja, con sus cuadros de stock)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Trazabilidad"
    _escribir_hoja(ws, corrida, lotes, productos, mediciones, stock)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _nombres_de_hoja(nombres):
    """Nombres válidos y únicos para las hojas de Excel (máx. 31 caracteres, sin []:*?/\\)."""
    usados, res = set(), []
    for n in nombres:
        base = re.sub(r"[\[\]:*?/\\]", "-", str(n or "").strip())[:31].strip() or "Corrida"
        nombre, k = base, 2
        while nombre.lower() in usados:
            sufijo = f" ({k})"
            nombre, k = base[: 31 - len(sufijo)] + sufijo, k + 1
        usados.add(nombre.lower())
        res.append(nombre)
    return res


def generar_trazabilidad_grupo_xlsx(hojas) -> bytes:
    """Un solo libro de Excel con las corridas de un reparto, una por hoja, en el orden de la secuencia de corridas
    (el mismo con el que se arrastra el saldo de un lote de una corrida a la siguiente). Solo la ÚLTIMA hoja lleva los
    cuadros de stock: así hay un único cuadro final y no se confunde con los saldos intermedios.
    hojas: lista de dicts {corrida, lotes, productos, mediciones, stock} (los mismos datos que generar_trazabilidad_xlsx)."""
    nombres = _nombres_de_hoja([h["corrida"].get("nombre") for h in hojas])
    wb = Workbook()
    wb.remove(wb.active)
    for i, (h, nombre) in enumerate(zip(hojas, nombres)):
        ws = wb.create_sheet(nombre)
        _escribir_hoja(ws, h["corrida"], h["lotes"], h["productos"], h["mediciones"], h.get("stock"),
                       con_stock_final=(i == len(hojas) - 1), hoja_final=nombres[-1])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
