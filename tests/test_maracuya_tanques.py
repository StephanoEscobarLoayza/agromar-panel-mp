"""Medición de tanques de maracuyá y paradas/tanques en el PDF de la corrida."""
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException

import maracuya
import maracuya_reportes as rep
import maracuya_tanques as tq


class Utilidades(unittest.TestCase):
    def test_numero_de_tanque(self):
        self.assertEqual(tq.numero_tanque("TK12"), 12)
        self.assertEqual(tq.numero_tanque(" tk 05 "), 5)
        self.assertIsNone(tq.numero_tanque("Tanque 3"))
        self.assertIsNone(tq.numero_tanque(None))

    def test_un_tanque_olvidado_queda_entre_sus_vecinos(self):
        t = datetime(2026, 6, 11, 8, 0)
        vecinos = [("TK11", t), ("TK13", t + timedelta(hours=2))]
        self.assertEqual(tq.instante_para_tanque(12, vecinos), t + timedelta(hours=1))
        self.assertIsNone(tq.instante_para_tanque(14, vecinos))                      # el último: se registra «ahora»
        self.assertEqual(tq.instante_para_tanque(10, vecinos), t - timedelta(minutes=1))

    def test_validaciones(self):
        base = dict(tanque="TK1", brix_inicial=11, brix_final=12, acidez=0.9)
        self.assertEqual(tq._validar(tq.DatosTanque(**base)), "TK1")
        for cambio in ({"tanque": "  "}, {"brix_inicial": 0}, {"brix_final": -1}, {"acidez": 0}, {"litros": -5}):
            with self.assertRaises(HTTPException):
                tq._validar(tq.DatosTanque(**{**base, **cambio}))


class Estructura(unittest.TestCase):
    def test_tablas_y_rutas(self):
        sql = " ".join(tq._DDL)
        self.assertIn("my_mediciones_tanque", sql)
        self.assertIn("REFERENCES my_corridas(id) ON DELETE CASCADE", sql)
        self.assertIn("my_tanque_lotes", sql)
        rutas = {(m, r.path) for r in maracuya.crear_router(None).routes for m in getattr(r, "methods", [])}
        for m, p in [("GET", "/api/maracuya/corridas/{corrida_id}/mediciones-tanque"), ("POST", "/api/maracuya/mediciones-tanque"),
                     ("POST", "/api/maracuya/mediciones-tanque/{medicion_id}"), ("DELETE", "/api/maracuya/mediciones-tanque/{medicion_id}")]:
            self.assertIn((m, p), rutas)


class PdfDeCorrida(unittest.TestCase):
    corrida = {"nombre": "11-Jun-JCC", "fecha": "2026-06-11", "codigo_lote_pt": "MY-260611-JCC", "mp_kg": 10000, "pt_kg": 4000, "estado": "cerrada"}

    def test_con_paradas_y_tanques(self):
        paradas = [
            {"hora_inicio": datetime(2026, 6, 11, 8), "hora_fin": datetime(2026, 6, 11, 9, 30), "duracion_minutos": 90, "area_proceso": "Estandarizado", "tipo_parada": "Espera", "descripcion_falla": "Tanque lleno"},
            {"hora_inicio": datetime(2026, 6, 11, 14), "hora_fin": None, "duracion_minutos": None, "area_proceso": "Extracción", "tipo_parada": "Mecánico", "tambien_en": "09-Jun-JSA"},
        ]
        tanques = [{"tanque": "TK1", "litros": 3000, "brix_inicial": 11.2, "brix_final": 12.0, "acidez": 0.89, "ph": 3.1, "ratio": 13.5}]
        pdf = rep.generar_reporte_corrida_pdf(self.corrida, [], [], paradas, tanques)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), len(rep.generar_reporte_corrida_pdf(self.corrida, [])))

    def test_sin_ellos_sigue_igual(self):
        self.assertTrue(rep.generar_reporte_corrida_pdf(self.corrida, [], None, None, None).startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
