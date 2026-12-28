"""Pruebas de las paradas de la campaña maracuyá que no dependen de la base de datos.

Se ejecutan con:  python -m unittest discover -s tests
"""
import json
import logging
import os
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
logging.disable(logging.CRITICAL)
sys.path.insert(0, str(RAIZ))
os.environ.setdefault("DATABASE_URL", "postgresql://usuario:clave@localhost:5432/prueba")

from fastapi import HTTPException  # noqa: E402

import maracuya  # noqa: E402
import maracuya_paradas as par  # noqa: E402


class Entradas(unittest.TestCase):
    def test_los_textos_se_limpian_y_los_vacios_quedan_sin_valor(self):
        p = par.DatosParada(hora_inicio="2026-06-10T08:00", turno=" DÍA ", equipo_afectado="  ", descripcion_falla=" Tanque lleno ")
        d = par._params(p)
        self.assertEqual(d["turno"], "DÍA")
        self.assertIsNone(d["equipo_afectado"])
        self.assertEqual(d["descripcion_falla"], "Tanque lleno")
        self.assertIsNone(d["hora_fin"])

    def test_la_hora_de_fin_no_puede_ser_anterior_a_la_de_inicio(self):
        par._validar_horas("2026-06-10T08:00", "2026-06-10T09:30")
        par._validar_horas("2026-06-10T08:00", None)
        with self.assertRaises(HTTPException) as e:
            par._validar_horas("2026-06-10T08:00", "2026-06-10T07:59")
        self.assertEqual(e.exception.status_code, 400)

    def test_una_hora_que_no_es_hora(self):
        with self.assertRaises(HTTPException) as e:
            par._validar_horas("ayer", None)
        self.assertEqual(e.exception.status_code, 400)
        self.assertIn("hora de inicio", e.exception.detail)

    def test_el_aviso_de_cruce_pide_confirmar(self):
        r = par._aviso_de_cruce((datetime(2026, 6, 10, 8, 0), datetime(2026, 6, 10, 9, 0)), "10-Jun-JCC")
        cuerpo = json.loads(r.body)
        self.assertEqual(r.status_code, 409)
        self.assertTrue(cuerpo["requiere_confirmacion"])
        self.assertIn("10-Jun-JCC", cuerpo["detail"])
        self.assertIn("10/06 08:00 a 10/06 09:00", cuerpo["detail"])

    def test_el_aviso_de_cruce_con_una_parada_en_curso(self):
        cuerpo = json.loads(par._aviso_de_cruce((datetime(2026, 6, 10, 8, 0), None)).body)
        self.assertIn("en curso", cuerpo["detail"])


class Tablas(unittest.TestCase):
    def test_la_tabla_de_paradas_esta_en_las_tablas_de_maracuya(self):
        ddl = "\n".join(maracuya._DDL)
        self.assertIn("CREATE TABLE IF NOT EXISTS my_paradas", ddl)
        self.assertIn("REFERENCES my_corridas(id) ON DELETE CASCADE", ddl.split("my_paradas")[1])
        self.assertIn("grupo_id", ddl)

    def test_las_rutas_estan_registradas(self):
        rutas = {(m, r.path) for r in maracuya.crear_router(None).routes for m in r.methods}
        for esperada in [("GET", "/api/maracuya/corridas/{corrida_id}/paradas"), ("GET", "/api/maracuya/paradas/export.xlsx"),
                         ("POST", "/api/maracuya/paradas"), ("POST", "/api/maracuya/paradas/{parada_id}/cerrar"),
                         ("POST", "/api/maracuya/paradas/{parada_id}"), ("DELETE", "/api/maracuya/paradas/{parada_id}")]:
            self.assertIn(esperada, rutas)


class ExcelDelPeriodo(unittest.TestCase):
    def test_el_libro_se_arma_con_las_filas_de_maracuya(self):
        from reporte_paradas import generar_paradas_periodo_xlsx
        filas = [{"corrida": "10-Jun-JCC", "turno": "DÍA", "hora_inicio": datetime(2026, 6, 10, 8, 0), "hora_fin": datetime(2026, 6, 10, 9, 30),
                  "min_total": 90, "area_proceso": "Estandarizado", "tipo_parada": "Espera producción", "equipo_afectado": "Tanque",
                  "descripcion_falla": "Tanque lleno", "responsable_solucion": "Maquinista", "solucion_obs": "Se esperó", "recomendacion": "Coordinar"},
                 {"corrida": "10-Jun-JCC", "turno": "NOCHE", "hora_inicio": datetime(2026, 6, 10, 22, 0), "hora_fin": None,
                  "min_total": None, "area_proceso": None, "tipo_parada": None, "equipo_afectado": None,
                  "descripcion_falla": "=SUMA(1)", "responsable_solucion": None, "solucion_obs": None, "recomendacion": None}]
        libro = generar_paradas_periodo_xlsx(date(2026, 6, 1), date(2026, 6, 30), filas)
        self.assertTrue(libro.startswith(b"PK"))
        self.assertGreater(len(libro), 5000)
        from io import BytesIO
        from openpyxl import load_workbook
        con_nombres = generar_paradas_periodo_xlsx(date(2026, 6, 1), date(2026, 6, 30), filas, turnos=par.TURNOS)
        celdas = {str(c.value) for hoja in load_workbook(BytesIO(con_nombres)).worksheets for fila in hoja.iter_rows() for c in fila}
        self.assertTrue({"Turno 1", "Turno 2"} <= celdas)
        self.assertFalse({"Noche", "NOCHE", "DÍA"} & celdas)


if __name__ == "__main__":
    unittest.main()
