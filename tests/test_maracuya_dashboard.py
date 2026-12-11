"""Pruebas del Dashboards de maracuyá (maracuya_dashboard.py): son funciones puras, no necesitan base de datos."""
import unittest
from datetime import date

import maracuya_dashboard as md


def corrida(i, fecha, tipo="JCC", mp=1000.0, pt=100.0, rend="auto", **extra):
    c = {"id": i, "hoja": f"hoja {i}", "fecha": fecha, "tipo_proceso": tipo, "variante": None, "codigo_lote_pt": f"MY-{i}",
         "mp_kg": mp, "pt_kg": pt, "rendimiento": (pt / mp if (rend == "auto" and pt and mp) else (None if rend == "auto" else rend)),
         "tambores": None, "peso_tambor_kg": None, "n_lotes": 1, "suma_lotes_kg": mp, "sin_proveedor": 0, "sin_procedencia": 0, "sin_brix": 0}
    c.update(extra)
    return c


LIM = {"primera": "2026-01-05", "ultima": "2026-03-30", "hoy": "2026-12-10"}


class FilaYAvisos(unittest.TestCase):
    def test_tipo_desconocido_va_a_otro(self):
        self.assertEqual(md.tipo_de({"tipo_proceso": "jcc"}), "JCC")
        self.assertEqual(md.tipo_de({"tipo_proceso": "XYZ"}), md.OTRO)

    def test_la_mp_sale_de_la_suma_de_lotes_si_la_hoja_no_la_trae(self):
        f = md.fila_de(corrida(1, "2026-01-10", mp=None, pt=50.0, suma_lotes_kg=500.0, rend=None))
        self.assertEqual(f["mp_kg"], 500.0)
        self.assertAlmostEqual(f["rend"], 0.1)

    def test_avisos_de_la_hoja(self):
        c = corrida(1, "2026-01-10", mp=1000.0, pt=100.0, suma_lotes_kg=1500.0, tambores=1, peso_tambor_kg=250.0, sin_proveedor=2)
        textos = " ".join(md.avisos_corrida(c))
        self.assertIn("no coincide con la materia prima", textos)
        self.assertIn("1 tambores × 250 kg", textos)
        self.assertIn("2 lotes sin proveedor", textos)
        self.assertEqual(md.avisos_corrida(corrida(2, "2026-01-10")), [])


class Resumen(unittest.TestCase):
    def setUp(self):
        self.corridas = [
            corrida(1, "2026-01-06", "JCC", mp=1000.0, pt=80.0),     # período anterior al de la prueba
            corrida(2, "2026-01-20", "JCC", mp=2000.0, pt=100.0),
            corrida(3, "2026-02-03", "JCC", mp=1000.0, pt=100.0),
            corrida(4, "2026-02-04", "JSC", mp=500.0, pt=150.0),
            corrida(5, "2026-02-10", "JSC", mp=500.0, pt=None, rend=None),   # sin producto terminado
        ]
        self.entregas = [
            {"corrida_id": 2, "proveedor": "A", "procedencia": "HUAURA", "kg": 1500.0},
            {"corrida_id": 2, "proveedor": "B", "procedencia": "HUAURA", "kg": 500.0},
            {"corrida_id": 3, "proveedor": "A", "procedencia": "BARRANCA", "kg": 1000.0},
            {"corrida_id": 4, "proveedor": None, "procedencia": None, "kg": 500.0},
            {"corrida_id": 1, "proveedor": "Z", "procedencia": "CASMA", "kg": 1000.0},   # fuera del período
        ]

    def armar(self, tipo=None, desde=date(2026, 1, 15), hasta=date(2026, 2, 14)):
        return md.armar(self.corridas, self.entregas, desde, hasta, tipo, LIM)

    def test_kpis_y_rendimiento_ponderado_por_mp(self):
        k = self.armar()["kpis"]
        self.assertEqual((k["corridas"], k["mp_kg"], k["pt_kg"], k["con_pt"]), (4, 4000.0, 350.0, 3))
        # (0.05·2000 + 0.10·1000 + 0.30·500) / 3500: la corrida sin producto terminado no entra en el rendimiento
        self.assertAlmostEqual(k["rend"], 350 / 3500, places=4)
        self.assertEqual(k["promedio_kg"], 1000.0)

    def test_los_totales_no_se_redondean_dos_veces(self):
        """487,559.45 kg debe mostrarse 487,559 (como en la lista de corridas), no 487,560 por haberlo pasado antes por un decimal."""
        self.corridas = [corrida(1, "2026-01-20", "JSC", mp=300000.25, pt=1.0), corrida(2, "2026-01-21", "JSC", mp=187559.2, pt=1.0)]
        self.entregas = []
        d = self.armar()
        self.assertEqual(round(d["kpis"]["mp_kg"]), 487559)
        self.assertEqual(round(d["total_periodo"]["mp_kg"]), 487559)
        self.assertEqual(round(d["por_tipo"][0]["mp_kg"]), 487559)
        self.assertEqual(round(sum(r["mp_kg"] for r in d["por_tipo"])), round(d["kpis"]["mp_kg"]))

    def test_compara_con_el_periodo_anterior_de_igual_duracion(self):
        d = self.armar()
        self.assertEqual(d["anterior"], {"desde": "2025-12-15", "hasta": "2026-01-14"})
        self.assertEqual(d["kpis_anterior"]["corridas"], 1)
        self.assertEqual(d["kpis_anterior"]["mp_kg"], 1000.0)

    def test_sin_datos_anteriores_no_hay_comparacion(self):
        d = self.armar(desde=date(2026, 1, 5), hasta=date(2026, 2, 14))
        self.assertIsNone(d["anterior"])
        self.assertIsNone(d["kpis_anterior"])

    def test_el_rendimiento_del_tipo_se_compara_con_su_ultima_corrida_anterior(self):
        por = {t["tipo"]: t for t in self.armar()["por_tipo"]}
        self.assertAlmostEqual(por["JCC"]["rend_anterior"], 0.08)
        self.assertEqual(por["JCC"]["corrida_anterior"]["nombre"], "hoja 1")
        self.assertIsNone(por["JSC"]["rend_anterior"])          # no había JSC antes del período

    def test_el_filtro_de_tipo_afecta_todo_menos_el_desglose_por_tipo(self):
        d = self.armar(tipo="JSC")
        self.assertEqual(d["kpis"]["corridas"], 2)
        self.assertEqual([t["tipo"] for t in d["por_tipo"]], ["JCC", "JSC"])
        self.assertEqual({f["tipo"] for f in d["corridas"]}, {"JSC"})

    def test_proveedores_y_procedencias_solo_del_periodo(self):
        d = self.armar()
        self.assertEqual(d["proveedores"][0], {"nombre": "A", "kg": 2500.0})
        self.assertNotIn("Z", [p["nombre"] for p in d["proveedores"]])
        self.assertIn({"nombre": "Sin especificar", "kg": 500.0}, d["proveedores"])
        self.assertEqual(d["procedencias"][0], {"nombre": "HUAURA", "kg": 2000.0})

    def test_muchos_proveedores_se_agrupan_en_otras(self):
        entregas = [{"corrida_id": 2, "proveedor": f"P{i:02d}", "procedencia": "X", "kg": 100.0 + i} for i in range(13)]
        top = md._top_por(entregas, {2}, "proveedor", 10)
        self.assertEqual(len(top), 11)
        self.assertTrue(top[-1]["nombre"].startswith("Otras (3)"))

    def test_el_mismo_proveedor_escrito_distinto_se_suma(self):
        self.assertEqual(md.clave_nombre("INVERSIONES GALHEC S.A.C."), md.clave_nombre("Inversiones Galhec SAC"))
        self.assertEqual(md.clave_nombre("GARCIA CASTILLO, CARLOS ALBERTO"), md.clave_nombre("GARCIA CASTILLO CARLOS ALBERTO"))
        self.assertNotEqual(md.clave_nombre("TRANSPORTES BRHEXIO SAC"), md.clave_nombre("TRANSPORTE BRHEXIO SAC"))   # no se adivina el plural
        entregas = [
            {"corrida_id": 2, "proveedor": "INVERSIONES GALHEC SAC", "procedencia": "X", "kg": 300.0},
            {"corrida_id": 2, "proveedor": "INVERSIONES GALHEC S.A.C.", "procedencia": "X", "kg": 200.0},
            {"corrida_id": 2, "proveedor": "INVERSIONES GALHEC SAC", "procedencia": "X", "kg": 100.0},
        ]
        self.assertEqual(md._top_por(entregas, {2}, "proveedor", 10), [{"nombre": "INVERSIONES GALHEC SAC", "kg": 600.0}])

    def test_total_del_periodo_suma_todos_los_tipos(self):
        d = self.armar(tipo="JSC")
        self.assertEqual(d["total_periodo"], {"mp_kg": 4000.0, "corridas": 4})

    def test_serie_en_bloques(self):
        d = self.armar()
        self.assertEqual(d["periodo"]["gran"], "dia")
        self.assertAlmostEqual(sum(b["mp_kg"] for b in d["serie"]), 4000.0)

    def test_el_dashboard_ya_no_trae_hojas_para_revisar_y_el_detalle_trae_mas_datos(self):
        self.corridas[1].update(suma_lotes_kg=2600.0, horas_pulpeado=10.0, brix_tk=11.5, volumen_litros=900.0, n_lotes=3)
        d = self.armar()
        self.assertNotIn("revisar", d)
        fila = next(f for f in d["corridas"] if f["id"] == 2)
        self.assertNotIn("avisos", fila)
        self.assertEqual((fila["horas"], fila["brix_tk"], fila["volumen_l"], fila["n_lotes"]), (10.0, 11.5, 900.0, 3))

    def test_tipo_no_valido_en_el_servidor(self):
        from fastapi import HTTPException
        import maracuya
        with self.assertRaises(HTTPException) as e:
            maracuya.dashboard(None, None, None, "NARANJA")
        self.assertEqual(e.exception.status_code, 400)


class Paradas(unittest.TestCase):
    """El tiempo parado del período: una parada compartida entre corridas en paralelo se cuenta una sola vez."""
    def setUp(self):
        from datetime import datetime
        self.corridas = [corrida(1, "2026-02-10"), corrida(2, "2026-02-10"), corrida(3, "2026-02-12")]
        d = datetime
        self.paradas = [
            {"corrida_id": 1, "hora_inicio": d(2026, 2, 10, 8), "hora_fin": d(2026, 2, 10, 9), "area_proceso": "Extracción", "tipo_parada": "Mecánico"},
            {"corrida_id": 2, "hora_inicio": d(2026, 2, 10, 8), "hora_fin": d(2026, 2, 10, 9), "area_proceso": "Extracción", "tipo_parada": "Mecánico"},
            {"corrida_id": 3, "hora_inicio": d(2026, 2, 12, 8), "hora_fin": None, "area_proceso": None, "tipo_parada": None},
        ]

    def test_minutos_y_cortes(self):
        r = md.armar(self.corridas, [], date(2026, 2, 1), date(2026, 2, 28), None, LIM, self.paradas)
        self.assertEqual(r["kpis"]["n_paradas"], 3)
        self.assertEqual(r["kpis"]["min_parado"], 60.0)              # las dos filas de la misma parada cuentan una vez
        self.assertEqual(r["kpis"]["min_parado_suma"], 120.0)        # la suma corrida por corrida
        self.assertEqual(r["paradas"]["por_area"], [{"nombre": "Extracción", "min": 120.0}])
        por_id = {c["id"]: c["min_parado"] for c in r["corridas"]}
        self.assertEqual(por_id, {1: 60.0, 2: 60.0, 3: 0.0})

    def test_sin_paradas_todo_en_cero(self):
        r = md.armar(self.corridas, [], date(2026, 2, 1), date(2026, 2, 28), None, LIM)
        self.assertEqual((r["kpis"]["n_paradas"], r["kpis"]["min_parado"], r["paradas"]["n"]), (0, 0.0, 0))

    def test_el_filtro_de_tipo_filtra_las_paradas(self):
        cs = [corrida(1, "2026-02-10", tipo="JSA"), corrida(2, "2026-02-10", tipo="JCC")]
        r = md.armar(cs, [], date(2026, 2, 1), date(2026, 2, 28), "JSA", LIM, self.paradas[:2])
        self.assertEqual(r["kpis"]["n_paradas"], 1)


def lote(num, fecha, prov="Agro S.A.C.", proc="Piura", neto=1000.0, con=950.0, brix=14.0, **extra):
    x = {"numero": num, "fecha_ingreso": fecha, "proveedor": prov, "procedencia": proc, "neto_kg": neto, "con_dscto_kg": con,
         "brix_recepcion": brix, "corridas": 1, "ultima": {"fecha": fecha or "2026-03-01", "nombre": "01-Mar-JCC"}}
    x.update(extra)
    return x


class LotesRecibidos(unittest.TestCase):
    LIM = {"primera": "2026-02-01", "ultima": "2026-03-31", "hoy": "2026-04-01"}

    def test_totales_brix_ponderado_y_descuento(self):
        ls = [lote(1, "2026-02-10", neto=1000, con=900, brix=14), lote(2, "2026-02-11", neto=3000, con=2850, brix=10)]
        r = md.armar_lotes(ls, date(2026, 2, 1), date(2026, 2, 28), self.LIM)["recibida"]
        self.assertEqual((r["lotes"], r["kg"], r["con_dscto_kg"]), (2, 4000.0, 3750.0))
        self.assertAlmostEqual(r["brix"], 11.0)                 # (14*1000 + 10*3000) / 4000
        self.assertAlmostEqual(r["dscto_pct"], 6.25)

    def test_solo_cuentan_los_lotes_del_periodo_y_se_compara_con_el_anterior(self):
        ls = [lote(1, "2026-01-20"), lote(2, "2026-02-10"), lote(3, "2026-02-20"), lote(4, "2026-03-20")]
        r = md.armar_lotes(ls, date(2026, 2, 1), date(2026, 2, 28), self.LIM)
        self.assertEqual(r["recibida"]["lotes"], 2)
        self.assertEqual(r["recibida_anterior"]["lotes"], 1)
        self.assertEqual([x["numero"] for x in r["lotes"]], [3, 2])       # los más recientes primero

    def test_sin_fecha_de_ingreso_usa_la_ultima_corrida(self):
        ls = [lote(1, None, ultima={"fecha": "2026-02-15", "nombre": "15-Feb-JCC"})]
        r = md.armar_lotes(ls, date(2026, 2, 1), date(2026, 2, 28), self.LIM)
        self.assertEqual(r["recibida"]["lotes"], 1)

    def test_el_mismo_proveedor_escrito_distinto_se_suma(self):
        ls = [lote(1, "2026-02-10", prov="Agro S.A.C."), lote(2, "2026-02-11", prov="AGRO SAC"), lote(3, "2026-02-12", prov="Otro")]
        r = md.armar_lotes(ls, date(2026, 2, 1), date(2026, 2, 28), self.LIM)
        self.assertEqual(r["proveedores"][0]["lotes"], 2)
        self.assertEqual(len(r["proveedores"]), 2)

    def test_sin_lotes_no_falla(self):
        r = md.armar_lotes([], date(2026, 2, 1), date(2026, 2, 28), {"primera": None, "ultima": None, "hoy": "2026-04-01"})
        self.assertEqual(r["recibida"]["lotes"], 0)
        self.assertIsNone(r["recibida"]["brix"])
        self.assertIsNone(r["recibida_anterior"])


if __name__ == "__main__":
    unittest.main()
