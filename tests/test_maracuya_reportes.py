"""Pruebas de los nombres de corrida y de los reportes de maracuyá (maracuya_reportes.py): funciones puras, sin base de datos."""
import unittest
import zipfile
from datetime import date
from io import BytesIO

import maracuya
import maracuya_dashboard as md
import maracuya_reportes as rep
from fastapi import HTTPException
from openpyxl import load_workbook


class NombreDeCorrida(unittest.TestCase):
    def test_nombre_como_en_naranja(self):
        self.assertEqual(md.nombre_de_codigo("MY-260505-JCC"), "05-May-JCC")
        self.assertEqual(md.nombre_de_codigo("MY-260911-JSC"), "11-Set-JSC")             # «Set», como se abrevia setiembre en Perú
        self.assertEqual(md.nombre_de_codigo("MY-261204-JSA"), "04-Dic-JSA")

    def test_el_mismo_dia_y_tipo_lleva_numero(self):
        self.assertEqual(md.nombre_de_codigo("MY-260505-JCC-2"), "05-May-JCC (2)")

    def test_si_no_tiene_la_forma_se_deja_igual(self):
        self.assertEqual(md.nombre_de_codigo("MY-1"), "MY-1")
        self.assertEqual(md.nombre_de_codigo("MY-261305-JCC"), "MY-261305-JCC")          # mes 13
        self.assertEqual(md.nombre_de_codigo(None), "")

    def test_la_fila_del_dashboard_usa_el_nombre_ordenado(self):
        f = md.fila_de({"id": 1, "hoja": "05.1-mayo-jcc my", "fecha": "2026-05-05", "tipo_proceso": "JCC", "variante": None,
                        "codigo_lote_pt": "MY-260505-JCC-2", "mp_kg": 1000, "pt_kg": 100, "rendimiento": 0.1})
        self.assertEqual(f["nombre"], "05-May-JCC (2)")


class VentanaDeCampana(unittest.TestCase):
    """Las campañas se reconocen por sus fechas: el servidor solo cuenta las corridas que caen dentro de ellas."""

    def test_sin_fechas_no_se_limita_nada(self):
        self.assertEqual(maracuya._donde("c", maracuya._ventana(None, None)), ("", {}))

    def test_campana_abierta_solo_tiene_inicio(self):
        donde, par = maracuya._donde("c", maracuya._ventana("2026-12-14", None))
        self.assertEqual(donde, "WHERE c.fecha >= :camp_d")
        self.assertEqual(par, {"camp_d": date(2026, 12, 14)})

    def test_campana_cerrada_tiene_inicio_y_fin(self):
        donde, par = maracuya._donde("x", maracuya._ventana("2026-01-19", "2026-09-11"))
        self.assertEqual(donde, "WHERE x.fecha >= :camp_d AND x.fecha <= :camp_h")
        self.assertEqual(par, {"camp_d": date(2026, 1, 19), "camp_h": date(2026, 9, 11)})

    def test_fechas_malas_se_rechazan(self):
        for d, h in (("14-12-2026", None), ("2026-12-14", "mañana"), ("2026-09-11", "2026-01-19")):
            with self.assertRaises(HTTPException):
                maracuya._ventana(d, h)

    def test_una_campana_nueva_sin_corridas_no_rompe_el_dashboard(self):
        limites = {"primera": None, "ultima": None, "hoy": "2026-12-14"}
        d = md.armar([], [], date(2026, 12, 14), date(2026, 12, 14), None, limites)
        self.assertEqual(d["kpis"]["corridas"], 0)
        self.assertEqual(d["corridas"], [])
        self.assertTrue(rep.generar_reporte_periodo_pdf(d).startswith(b"%PDF"))


class Rutas(unittest.TestCase):
    def test_la_ruta_del_orden_va_antes_que_la_de_una_corrida(self):
        """`/corridas/orden` tiene que registrarse antes que `/corridas/{corrida_id}`; si no, «orden» se tomaría por un número."""
        rutas = [(r.path, sorted(r.methods)) for r in maracuya.crear_router(None).routes]
        paths = [p for p, m in rutas if "POST" in m]
        self.assertLess(paths.index("/api/maracuya/corridas/orden"), paths.index("/api/maracuya/corridas/{corrida_id}"))
        for esperada in ("/api/maracuya/corridas/{corrida_id}/finalizar", "/api/maracuya/corridas/{corrida_id}/reabrir"):
            self.assertIn(esperada, paths)
        gets = [p for p, m in rutas if "GET" in m]
        for esperada in ("/api/maracuya/corridas/{corrida_id}/reporte.pdf", "/api/maracuya/corridas/{corrida_id}/trazabilidad.xlsx", "/api/maracuya/reporte-periodo.pdf"):
            self.assertIn(esperada, gets)


CORRIDA = {"id": 7, "hoja": "11-Septiembre-jsc my", "nombre": "11-Set-JSC", "fecha": "2026-09-11", "tipo_proceso": "JSC", "variante": "ORG NP",
           "codigo_lote_pt": "MY-260911-JSC", "mp_kg": 24500.0, "pt_kg": 2640.0, "rendimiento": 0.1078, "tambores": 12, "peso_tambor_kg": 220.0,
           "horas_pulpeado": 9.5, "volumen_litros": 2300.0, "brix_tk": 14.2, "densidad": 1.05, "semilla_kg": 800.0, "cascara_kg": 1200.0, "estado": "cerrada"}
LOTES = [
    {"lote_numero": 2901, "proveedor": "AGRO SAC", "procedencia": "Piura", "distrito": "Sullana", "fecha_ingreso": "2026-09-09", "peso_neto_kg": 12500.0,
     "mallas": 10, "kg_dscto": 50.0, "peso_con_dscto_kg": 12450.0, "brix_recepcion": 13.5, "brix_linea": 14.0},
    {"lote_numero": 2902, "proveedor": None, "procedencia": None, "distrito": None, "fecha_ingreso": None, "peso_neto_kg": 12050.0,
     "mallas": None, "kg_dscto": None, "peso_con_dscto_kg": 12050.0, "brix_recepcion": None, "brix_linea": None},
]


class Reportes(unittest.TestCase):
    def test_pdf_de_una_corrida(self):
        pdf = rep.generar_reporte_corrida_pdf(CORRIDA, LOTES, ["La suma de los lotes no coincide con el resumen."])
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 3000)

    TANQUES = [{"tanque": "TK1", "litros": 1000.0, "brix_inicial": 10.0, "brix_final": 11.0, "acidez": 3.0, "ph": 2.9, "ratio": 3.67, "lotes": [2901]},
               {"tanque": "TK2", "litros": 3000.0, "brix_inicial": 11.0, "brix_final": 12.0, "acidez": 3.1, "ph": 2.9, "ratio": 3.87, "lotes": [2902]}]

    def test_brix_promedio_de_los_tanques(self):
        self.assertEqual(rep.brix_promedio_tanques(self.TANQUES), (11.75, True))              # (11×1000 + 12×3000) / 4000
        sin_litros = [self.TANQUES[0], {**self.TANQUES[1], "litros": None}]
        self.assertEqual(rep.brix_promedio_tanques(sin_litros), (11.5, False))                # si falta un dato de litros: (11 + 12) / 2
        sin_brix = [self.TANQUES[0], {**self.TANQUES[1], "brix_final": None}]
        self.assertEqual(rep.brix_promedio_tanques(sin_brix), (11.0, True))                   # un tanque sin Brix final no entra
        self.assertEqual(rep.brix_promedio_tanques([]), (None, False))

    def test_el_pdf_y_el_excel_traen_el_brix_promedio_de_los_tanques(self):
        pdf = rep.generar_reporte_corrida_pdf(CORRIDA, LOTES, None, None, self.TANQUES)
        self.assertTrue(pdf.startswith(b"%PDF"))
        wb = load_workbook(BytesIO(rep.generar_trazabilidad_xlsx(CORRIDA, LOTES, self.TANQUES)))
        valores = [c.value for fila in wb["Tanques"].iter_rows() for c in fila if c.value is not None]
        self.assertIn("Brix final promedio", valores)
        self.assertIn("SUMPRODUCT(C9:C10,F9:F10)", wb["Tanques"]["F11"].value)                # contando los litros
        self.assertEqual([wb["Tanques"][r].value for r in ("F9", "F10", "E6")], [11, 12, "=F11"])
        ws = wb.worksheets[0]
        resumen = {f[1].value: f[6].value for f in ws.iter_rows(min_row=1, max_row=40) if f[1].value}
        self.assertEqual(resumen.get("Brix Promedio TK"), 11.75)                          # el promedio de los tanques
        self.assertEqual(resumen.get("Volumen  litros"), 2300.0)

    def test_el_pdf_trae_el_jugo_obtenido(self):
        import pypdf
        sin_volumen = {**CORRIDA, "volumen_litros": None}
        self.assertEqual(rep.jugo_obtenido(sin_volumen, self.TANQUES), 4000.0)                  # 1000 + 3000 litros de los tanques
        self.assertEqual(rep.jugo_obtenido({**CORRIDA, "volumen_litros": 2300.0}, self.TANQUES), 2300.0)   # manda el volumen anotado
        self.assertIsNone(rep.jugo_obtenido(sin_volumen, []))
        pdf = rep.generar_reporte_corrida_pdf(sin_volumen, LOTES, None, None, self.TANQUES)
        texto = " ".join(p.extract_text() for p in pypdf.PdfReader(BytesIO(pdf)).pages)
        self.assertIn("4,000 L", texto)
        js = rep.jugo_simple(sin_volumen, LOTES, self.TANQUES)
        self.assertEqual(js["brix"], 11.75)
        self.assertAlmostEqual(js["masa_kg"], 4000.0 * js["densidad"])
        self.assertAlmostEqual(js["rend"], js["masa_kg"] / sin_volumen["mp_kg"])
        self.assertIn("RENDIMIENTO DE JUGO SIMPLE", texto.upper())

    def test_el_titulo_de_una_seccion_no_queda_en_otra_pagina_que_su_tabla(self):
        import pypdf
        parada = {"hora_inicio": "2026-09-11T17:27:00", "hora_fin": "2026-09-11T17:34:00", "duracion_minutos": 7, "area_proceso": "Abastecimiento",
                  "tipo_parada": "Operativo", "descripcion_falla": "Se presentó una parada operativa en el área de abastecimiento por atoro de la tolva. " * 2}
        for n in range(1, 30):                                                               # con distinto largo, el corte de página cae en sitios distintos
            pdf = rep.generar_reporte_corrida_pdf(CORRIDA, [LOTES[0]] * n, None, [parada], self.TANQUES)
            paginas = [p.extract_text() for p in pypdf.PdfReader(BytesIO(pdf)).pages]
            self.assertIn("Resumen", paginas[0], f"la primera página quedó solo con la cabecera con {n} lotes")
            for titulo, columna in (("Paradas registradas", "Falla"), ("Medición de tanques", "Ratio")):
                con_titulo = next(p for p in paginas if titulo in p)
                self.assertIn(columna, con_titulo, f"{titulo} quedó separado de su tabla con {n} lotes")

    def test_el_periodo_suma_el_jugo_y_los_productos(self):
        corridas = [{"mp_kg": 1000.0, "neto_kg": 1100.0, "pt_kg": 100.0, "tambores": 1, "jugo": {"litros": 300.0, "masa_kg": 312.0},
                     "productos": [{"producto": "Aroma Maracuyá", "tambores": 1.0, "pt_kg": 180.0}]},
                    {"mp_kg": 500.0, "neto_kg": 500.0, "pt_kg": 50.0, "tambores": 1, "jugo": None, "productos": []}]
        jugo = rep._totales_de_jugo(corridas)
        self.assertEqual((jugo["litros"], jugo["masa_kg"]), (300.0, 312.0))
        self.assertAlmostEqual(jugo["rend"], 0.312)                                  # solo cuenta la MP de la corrida con jugo
        self.assertEqual(rep._productos_del_periodo(corridas), [["Aroma Maracuyá", 1.0, 180.0], ["Producto terminado", 1.0, 50.0]])
        self.assertIsNone(rep._totales_de_jugo([corridas[1]]))

    def test_los_productos_registrados_salen_en_el_pdf_y_el_excel(self):
        productos = [{"producto": "Jugo Concentrado Congelado Maracuyá Convencional", "tambores": 9.0, "peso_tambor_kg": 250.0, "pt_kg": 2250.0,
                      "volumen_litros": None, "cuenta_como_pt": True, "observaciones": None},
                     {"producto": "Saldo", "tambores": 1.0, "peso_tambor_kg": 220.0, "pt_kg": 220.0, "volumen_litros": None, "cuenta_como_pt": False, "observaciones": None}]
        self.assertEqual(rep._detalle_producto(productos[0]), "9 tambores × 250 kg")
        self.assertEqual(rep._detalle_producto(productos[1]), "1 tambor × 220 kg")
        pdf = rep.generar_reporte_corrida_pdf(CORRIDA, LOTES, None, None, self.TANQUES, productos)
        import pypdf
        texto = "\n".join(p.extract_text() for p in pypdf.PdfReader(BytesIO(pdf)).pages)
        self.assertIn("Jugo Concentrado Congelado", texto)
        self.assertNotIn("Pulpa de maracuyá", texto)
        wb = load_workbook(BytesIO(rep.generar_trazabilidad_xlsx(CORRIDA, LOTES, None, None, productos)))
        self.assertEqual(wb["Productos"]["A4"].value, "Jugo Concentrado Congelado Maracuyá Convencional")
        self.assertEqual(wb["Productos"]["F5"].value, "No")

    def test_la_densidad_sale_de_la_tabla_de_la_hoja_de_planta(self):
        import maracuya_ficha_xlsx as f
        self.assertEqual(f.densidad_para(11.3), 1.04248)
        self.assertEqual(f.densidad_para(10.99), 1.04123)          # se redondea a un decimal: 11.0
        self.assertEqual(f.densidad_para(11.4), 1.0429)            # en la hoja de planta trae 1.029 (error de digitación)
        self.assertIsNone(f.densidad_para(20))
        self.assertIsNone(f.densidad_para(None))

    def test_el_excel_de_una_corrida_sin_lotes_ni_datos_no_falla(self):
        datos = rep.generar_trazabilidad_xlsx({"id": 1, "hoja": "19-diciembre-jcc my", "fecha": "2026-12-19", "tipo_proceso": "JCC", "codigo_lote_pt": "MY-261219-JCC",
                                               "estado": "abierta"}, [])
        self.assertEqual(load_workbook(BytesIO(datos)).worksheets[0].title, "19-diciembre-jcc my")

    def test_pdf_de_una_corrida_casi_vacia(self):
        pdf = rep.generar_reporte_corrida_pdf({"id": 1, "hoja": "x", "fecha": "2026-12-10", "tipo_proceso": "JCC", "codigo_lote_pt": "MY-261210-JCC", "estado": "abierta"}, [])
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_excel_de_trazabilidad(self):
        datos = rep.generar_trazabilidad_xlsx(CORRIDA, LOTES)
        self.assertTrue(zipfile.is_zipfile(BytesIO(datos)))
        wb = load_workbook(BytesIO(datos))
        self.assertEqual(wb.sheetnames, ["11-Septiembre-jsc my"])         # la hoja se llama como en el Excel de planta
        ws = wb.worksheets[0]
        self.assertEqual(ws["B2"].value, "FECHA DE PROCESO:")
        self.assertEqual(ws["B4"].value, "MARACUYA  11 Set")
        self.assertEqual([ws.cell(row=5, column=c).value for c in (2, 3, 10, 13)], ["proceso", "Lote", "Peso Neto ", "peso con descuento"])
        valores = [c.value for fila in ws.iter_rows() for c in fila if c.value is not None]
        self.assertIn(2901, valores)
        self.assertEqual(ws["M6"].value, "=+J6-P6*J6")                                 # las cuentas son fórmulas, como en la hoja de planta
        self.assertEqual(ws["J8"].value, "=SUM(J6:J7)")

    def _dashboard(self, corridas):
        mp = sum(c["mp_kg"] for c in corridas)
        return {
            "periodo": {"desde": "2026-01-01", "hasta": "2026-09-30"},
            "kpis": {"mp_kg": mp, "corridas": len(corridas), "promedio_kg": mp / len(corridas) if corridas else None, "pt_kg": 500.0, "tambores": 5, "rend": 0.1},
            "por_tipo": [{"tipo": "JSC", "corridas": len(corridas), "mp_kg": mp, "pt_kg": 500.0, "rend": 0.1}] if corridas else [],
            "corridas": [{"id": i, "fecha": "2026-09-11", "nombre": f"{i:02d}-Set-JSC", "tipo": "JSC", "mp_kg": c["mp_kg"], "pt_kg": 500.0, "rend": 0.1}
                         for i, c in enumerate(corridas, 1)],
            "proveedores": [{"nombre": "AGRO SOCIEDAD ANONIMA CERRADA", "kg": mp}] if corridas else [],
            "procedencias": [{"nombre": "Piura", "kg": mp}] if corridas else [],
        }

    def test_pdf_de_un_periodo(self):
        pdf = rep.generar_reporte_periodo_pdf(self._dashboard([CORRIDA, {**CORRIDA, "mp_kg": 20000.0}]))
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_pdf_de_un_periodo_sin_corridas(self):
        d = self._dashboard([])
        d["kpis"].update({"mp_kg": 0, "corridas": 0, "promedio_kg": None, "pt_kg": None, "tambores": None, "rend": None})
        self.assertTrue(rep.generar_reporte_periodo_pdf(d).startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
