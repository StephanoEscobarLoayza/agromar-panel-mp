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

    def test_pdf_de_una_corrida_casi_vacia(self):
        pdf = rep.generar_reporte_corrida_pdf({"id": 1, "hoja": "x", "fecha": "2026-12-10", "tipo_proceso": "JCC", "codigo_lote_pt": "MY-261210-JCC", "estado": "abierta"}, [])
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_excel_de_trazabilidad(self):
        tambores = [{"numero": i, "codigo": f"MY-260911-JSC-{i:03d}", "peso_kg": None} for i in range(1, 4)]
        datos = rep.generar_trazabilidad_xlsx(CORRIDA, LOTES, tambores)
        self.assertTrue(zipfile.is_zipfile(BytesIO(datos)))
        wb = load_workbook(BytesIO(datos))
        self.assertEqual(wb.sheetnames, ["Trazabilidad", "Tambores"])
        ws = wb["Trazabilidad"]
        self.assertIn("11-Set-JSC", ws["A1"].value)
        valores = [c.value for fila in ws.iter_rows() for c in fila if c.value is not None]
        self.assertIn(2901, valores)
        self.assertEqual(wb["Tambores"]["C4"].value, 220.0)               # sin peso propio, el del tambor «nominal» de la corrida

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
