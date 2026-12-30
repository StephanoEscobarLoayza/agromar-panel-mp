"""Pruebas de las piezas de la campaña maracuyá que no dependen de la base de datos.

Se ejecutan con:  python -m unittest discover -s tests
"""
import os
import sys
import logging
import unittest
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
logging.disable(logging.CRITICAL)
sys.path.insert(0, str(RAIZ))
os.environ.setdefault("DATABASE_URL", "postgresql://usuario:clave@localhost:5432/prueba")

import maracuya  # noqa: E402
import importar_maracuya as imp  # noqa: E402


class CodigosYRangos(unittest.TestCase):
    def test_codigo_de_lote_y_tambor(self):
        self.assertEqual(maracuya.codigo_lote_pt(date(2026, 5, 15), "JCC"), "MY-260515-JCC")
        self.assertEqual(maracuya.codigo_lote_pt(date(2026, 5, 5), "JCC", 2), "MY-260505-JCC-2")
        self.assertEqual(maracuya.codigo_tambor("MY-260515-JCC", 7), "MY-260515-JCC-007")

    def test_rangos(self):
        self.assertEqual(maracuya.rangos([5, 1, 2, 3, 8, 9]), [[1, 3], [5, 5], [8, 9]])
        self.assertEqual(maracuya.rangos([]), [])

    def test_texto_de_rangos(self):
        self.assertEqual(maracuya.texto_rangos([1, 2, 3]), "1 al 3")
        self.assertEqual(maracuya.texto_rangos([4]), "4")
        self.assertEqual(maracuya.texto_rangos([1, 2]), "1 y 2")
        self.assertEqual(maracuya.texto_rangos([1, 2, 3, 5, 8, 9, 10]), "1 al 3, 5 y 8 al 10")
        self.assertEqual(maracuya.texto_rangos([]), "—")

    def test_normalizar_codigo_escrito_a_mano(self):
        self.assertEqual(maracuya._norm("  my-260515-jcc -017 "), "MY-260515-JCC-017")


class LecturaDelExcel(unittest.TestCase):
    def test_nombre_de_hoja(self):
        hoy = date(2026, 12, 30)
        self.assertEqual(imp.datos_del_nombre("15-mayo-jcc my", hoy), (date(2026, 5, 15), "JCC", None))
        self.assertEqual(imp.datos_del_nombre("05.1-mayo-jcc my", hoy), (date(2026, 5, 5), "JCC", None))
        self.assertEqual(imp.datos_del_nombre("11-Septiembre-jsc my NP org ", hoy), (date(2026, 9, 11), "JSC", "ORG NP"))
        self.assertEqual(imp.datos_del_nombre("09-junio-jsa my  ", hoy), (date(2026, 6, 9), "JSA", None))
        self.assertIsNone(imp.datos_del_nombre("TOTAL MP-MAYO-JUNIO", hoy))

    def test_el_anio_sale_de_cuando_llego_la_fruta(self):
        self.assertEqual(imp.datos_del_nombre("05-enero-jcc my", date(2026, 12, 30))[0], date(2027, 1, 5))       # enero tras fruta de diciembre
        self.assertEqual(imp.datos_del_nombre("29-diciembre-jcc my", date(2027, 1, 3))[0], date(2026, 12, 29))    # diciembre subido en enero

    def test_la_misma_hoja_escrita_distinto(self):
        self.assertEqual(imp.clave_hoja("14-Diciembre-JCC MY"), imp.clave_hoja("14-diciembre-jcc my"))
        self.assertEqual(imp.clave_hoja(" 05 - Enero - jcc  my 2027"), imp.clave_hoja("5-enero-jcc my"))
        self.assertNotEqual(imp.clave_hoja("05.1-mayo-jcc my"), imp.clave_hoja("05-mayo-jcc my"))

    def test_numeros_que_vienen_como_texto(self):
        self.assertEqual(imp.num("2000"), 2000.0)
        self.assertEqual(imp.num("  "), None)
        self.assertEqual(imp.num("       "), None)
        self.assertEqual(imp.num(None), None)
        self.assertEqual(imp.num(12.5), 12.5)
        self.assertEqual(imp.entero("73.0"), 73)


class Avisos(unittest.TestCase):
    def _corrida(self, **kw):
        base = {"mp_kg": 1000.0, "tambores": 4, "peso_tambor_kg": 250.0, "pt_kg": 1000.0}
        base.update(kw)
        return base

    def _lote(self, **kw):
        base = {"peso_con_dscto_kg": 1000.0, "proveedor": "X", "procedencia": "HUAURA", "brix_recepcion": 12.0}
        base.update(kw)
        return base

    def test_sin_diferencias_no_avisa(self):
        self.assertEqual(maracuya._alertas(self._corrida(), [self._lote()]), [])

    def test_materia_prima_distinta_de_la_suma_de_lotes(self):
        av = maracuya._alertas(self._corrida(mp_kg=800.0), [self._lote()])
        self.assertEqual(len(av), 1)
        self.assertIn("no coincide", av[0])

    def test_producto_terminado_distinto_de_tambores_por_peso(self):
        av = maracuya._alertas(self._corrida(pt_kg=1100.0), [self._lote()])
        self.assertEqual(len(av), 1)
        self.assertIn("tambores", av[0])

    def test_datos_vacios_en_lotes(self):
        av = maracuya._alertas(self._corrida(), [self._lote(proveedor=None), self._lote(procedencia="")])
        self.assertTrue(any("sin proveedor" in a for a in av))
        self.assertTrue(any("sin procedencia" in a for a in av))


class RegistroDeCorridas(unittest.TestCase):
    """Las validaciones del registro manual (no necesitan base de datos)."""

    def setUp(self):
        import maracuya_registro as reg
        self.reg = reg

    def _error(self, funcion, *args):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as e:
            funcion(*args)
        return e.exception.detail

    def test_nombre_de_hoja_como_en_el_excel(self):
        r = self.reg
        self.assertEqual(r.nombre_hoja(date(2026, 5, 15), "JCC", None, 1), "15-mayo-jcc my")
        self.assertEqual(r.nombre_hoja(date(2026, 5, 5), "JCC", None, 2), "05.1-mayo-jcc my")
        self.assertEqual(r.nombre_hoja(date(2026, 9, 11), "JSC", "ORG NP", 1), "11-septiembre-jsc my NP org")
        # lo que se genera aquí lo entiende el lector de hojas: al sincronizar el Excel no se duplica
        for fecha, tipo, var, k in [(date(2026, 5, 5), "JCC", None, 2), (date(2026, 9, 11), "JSC", "ORG NP", 1), (date(2026, 12, 1), "JSA", None, 1)]:
            self.assertEqual(imp.datos_del_nombre(r.nombre_hoja(fecha, tipo, var, k), fecha), (fecha, tipo, var))

    def test_el_peso_con_descuento_sale_del_neto_menos_el_descuento(self):
        l = self.reg.validar_lote(self.reg.LoteEntrada(lote_numero=9515, peso_neto_kg=1000, kg_dscto=50))
        self.assertEqual((l["peso_con_dscto_kg"], l["kg_dscto"], l["pct_dscto"]), (950.0, 50.0, 0.05))
        l = self.reg.validar_lote(self.reg.LoteEntrada(lote_numero=1, peso_neto_kg=800))
        self.assertEqual((l["peso_con_dscto_kg"], l["kg_dscto"]), (800.0, None))
        l = self.reg.validar_lote(self.reg.LoteEntrada(lote_numero=1, peso_neto_kg=800, peso_con_dscto_kg=760))
        self.assertEqual(l["kg_dscto"], 40.0)

    def test_lote_con_datos_imposibles(self):
        r = self.reg
        self.assertIn("mayor", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, peso_neto_kg=100, kg_dscto=150)))
        self.assertIn("entre", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, peso_neto_kg=0)))
        self.assertIn("no es válido", self._error(r.validar_lote, r.LoteEntrada(lote_numero=0, peso_neto_kg=10)))
        self.assertIn("entre", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, peso_neto_kg=10, brix_recepcion=150)))
        self.assertIn("fecha", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, peso_neto_kg=10, fecha_ingreso="ayer")))
        self.assertIn("futura", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, peso_neto_kg=10, fecha_ingreso="2099-01-01")))

    def test_un_lote_que_todavia_esta_ingresando_se_guarda_sin_kg(self):
        r = self.reg
        l = r.validar_lote(r.LoteEntrada(lote_numero=11580, brix_recepcion=10.45))
        self.assertEqual((l["peso_neto_kg"], l["peso_con_dscto_kg"], l["kg_dscto"], l["pct_dscto"]), (None, None, None, None))
        self.assertIn("peso neto", self._error(r.validar_lote, r.LoteEntrada(lote_numero=1, kg_dscto=5)))

    def test_avisa_de_los_lotes_sin_kg(self):
        import maracuya_dashboard
        self.assertIn("1 lote con peso pendiente.", maracuya_dashboard.avisos_corrida({"n_lotes": 2, "sin_kg": 1}))

    def test_tambores_esperados_con_la_formula_de_planta(self):
        import maracuya
        self.assertEqual(maracuya.tambores_esperados("JCC", 2000 * 11 + 3000 * 12), 4.6)      # 58 000 ÷ 50 ÷ 250
        self.assertIsNone(maracuya.tambores_esperados("JSA", 58000))
        self.assertIsNone(maracuya.tambores_esperados("JCC", None))

    def test_descuento_por_porcentaje_como_en_la_hoja(self):
        r = self.reg
        self.assertEqual(r.calcular_descuento(8301.8, 5), (415.09, 0.05, 7886.71))
        self.assertEqual(r.calcular_descuento(10848.3, 12), (1301.8, 0.12, 9546.5))
        self.assertEqual(r.calcular_descuento(500, None), (None, None, 500))
        self.assertEqual(r.calcular_descuento(500, 0), (0.0, 0.0, 500.0))

    def test_texto_de_lote_se_limpia(self):
        l = self.reg.validar_lote(self.reg.LoteEntrada(lote_numero=3, peso_neto_kg=10, proveedor="  Agro   Sol  S.A.C. ", procedencia=" huaura ", distrito=""))
        self.assertEqual((l["proveedor"], l["procedencia"], l["distrito"]), ("Agro Sol S.A.C.", "HUAURA", None))

    def test_campos_de_la_corrida(self):
        r = self.reg
        self.assertIn("entre", self._error(r.validar_campos, r.CorridaCampos(horas_pulpeado=500), False))
        self.assertIn("tambores", self._error(r.validar_campos, r.CorridaCampos(tambores=1500), False))
        solo = r.validar_campos(r.CorridaCampos(pt_kg=1234.5678), True)
        self.assertEqual(solo, {"pt_kg": 1234.57})                      # al corregir solo se tocan los campos indicados
        todos = r.validar_campos(r.CorridaCampos(), False)
        self.assertTrue(all(v is None for v in todos.values()))


if __name__ == "__main__":
    unittest.main()
