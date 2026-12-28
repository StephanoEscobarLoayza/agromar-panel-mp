"""Pruebas de la hoja de recepción de maracuyá (maracuya_recepcion.py y su uso en el dashboard): no necesitan base de datos ni internet."""
import unittest
from datetime import date

from fastapi import HTTPException

import maracuya_dashboard as md
import maracuya_recepcion as rc

ENCABEZADO = ["LOTE", "PROVEEDOR", "PROCEDENCIA", "FECHA DE INGRESO", "BRIX RECEPCIÓN", "MALLAS", "PALLETS", "PESO NETO", "ESTADO", "UBICACIÓN", "Observaciones"]


def fila(lote, prov="AGRO SAC", proc="HUARMEY", fecha="11/12/2026", brix="10,06", mallas="101", pallets="10", peso="4.859,90", estado="SALDO", ubic="PATIO", obs=""):
    return [lote, prov, proc, fecha, brix, mallas, pallets, peso, estado, ubic, obs]


def pestana(lotes, hora_inicio=None, saldo_final=None, saldo_anterior=None, anterior=None):
    filas = [[""] * 11, ["MY CAMPAÑA"], [""], ENCABEZADO] + lotes + [[""]]
    filas.append(["", "TIEMPO DE CORRIDA"])
    filas.append(["", "HORA INICIO", "", hora_inicio or ""])
    if anterior:
        filas.append(["Hoja anterior", anterior])
    for i, (n, kg) in enumerate((saldo_anterior or {}).items()):          # a la derecha: columnas N..Q (13..16)
        while len(filas) <= 5 + i:
            filas.append([])
        f = filas[5 + i] + [""] * (17 - len(filas[5 + i]))
        f[13], f[16] = str(n), str(kg).replace(".", ",")
        filas[5 + i] = f
    for i, (n, kg) in enumerate((saldo_final or {}).items()):             # y «LOTES CORRIDA»: columnas S..V (18..21)
        while len(filas) <= 5 + i:
            filas.append([])
        f = filas[5 + i] + [""] * (22 - len(filas[5 + i]))
        f[18], f[21] = str(n), str(kg).replace(".", ",")
        filas[5 + i] = f
    return filas


class Valores(unittest.TestCase):
    def test_numeros_como_los_escribe_la_hoja(self):
        self.assertEqual(rc.numero("4.859,90"), 4859.9)
        self.assertEqual(rc.numero("10,06"), 10.06)
        self.assertEqual(rc.numero("7848,71"), 7848.71)
        self.assertEqual(rc.numero("22.985"), 22985.0)
        # la hoja de Google entrega los números con coma de miles y punto decimal
        self.assertEqual(rc.numero("4,859.90"), 4859.9)
        self.assertEqual(rc.numero("5,568.00"), 5568.0)
        self.assertEqual(rc.numero("22,985.50"), 22985.5)
        self.assertEqual(rc.numero("10.06"), 10.06)
        self.assertEqual(rc.numero("788.10"), 788.1)
        self.assertEqual(rc.numero("7,345"), 7345.0)
        self.assertEqual(rc.brix("10.060"), 10.06)
        self.assertEqual(rc.brix("11.56"), 11.56)
        self.assertIsNone(rc.numero(""))
        self.assertIsNone(rc.numero("SALDO"))

    def test_fechas(self):
        self.assertEqual(rc.fecha("11/12/2026"), date(2026, 12, 11))
        self.assertEqual(rc.fecha("16/12/26"), date(2026, 12, 16))
        self.assertIsNone(rc.fecha("sin fecha"))

    def test_enlace(self):
        s, g = rc.leer_enlace("https://docs.google.com/spreadsheets/d/10shq6tNrzvNGBx8lUBSbY_-R2mVOfu_Kv4J36x3F5J0/edit?gid=706637093#gid=706637093")
        self.assertEqual((s, g), ("10shq6tNrzvNGBx8lUBSbY_-R2mVOfu_Kv4J36x3F5J0", "706637093"))
        with self.assertRaises(HTTPException):
            rc.leer_enlace("https://ejemplo.com/hoja")


class UnaPestana(unittest.TestCase):
    def test_lee_los_lotes_y_corta_en_tiempo_de_corrida(self):
        p = rc.leer_pestana(pestana([fila("11398"), fila("11399", peso="7.345,20", estado="EN ESPERA"), ["", "", "", ""]], hora_inicio="14/12/2026 08:00"))
        self.assertEqual([l["lote_numero"] for l in p["lotes"]], [11398, 11399])
        self.assertEqual(p["lotes"][0]["peso_neto_kg"], 4859.9)
        self.assertEqual(p["lotes"][0]["brix_recepcion"], 10.06)
        self.assertEqual(p["lotes"][0]["mallas"], 101)
        self.assertEqual(p["lotes"][1]["estado"], "EN ESPERA")
        self.assertEqual(p["fecha"], date(2026, 12, 14))

    def test_fecha_por_hoja_anterior_y_saldos(self):
        p = rc.leer_pestana(pestana([], anterior="14/12/2026", saldo_anterior={11405: 7848.71}, saldo_final={11398: 2429.95}))
        self.assertEqual(p["fecha"], date(2026, 12, 15))
        self.assertEqual(p["saldo_anterior"], {11405: 7848.71})
        self.assertEqual(p["saldo_final"], {11398: 2429.95})

    def test_sin_tabla_no_devuelve_lotes(self):
        self.assertEqual(rc.leer_pestana([["nada"], ["aquí"]])["lotes"], [])


class VariasPestanas(unittest.TestCase):
    def test_estado_de_la_mas_reciente_y_saldo(self):
        a = rc.leer_pestana(pestana([fila("11405", estado="EN ESPERA"), fila("11398")], hora_inicio="14/12/2026", saldo_final={11405: 7848.71, 11398: 2429.95}))
        b = rc.leer_pestana(pestana([fila("11405", estado="SALDO"), fila("11398", estado="FINALIZÓ")], hora_inicio="16/12/2026", saldo_anterior={11405: 7848.71}))
        j = rc.juntar([b, a])                                    # el orden en que llegan no importa
        por = {l["lote_numero"]: l for l in j["lotes"]}
        self.assertEqual(por[11405]["estado"], "SALDO")
        self.assertEqual(por[11405]["saldo_kg"], 7848.71)
        self.assertEqual(por[11398]["estado"], "FINALIZÓ")
        self.assertEqual(por[11398]["saldo_kg"], 0.0)

    def test_en_espera_es_todo_su_peso(self):
        j = rc.juntar([rc.leer_pestana(pestana([fila("1", estado="EN ESPERA", peso="1.000,00")], hora_inicio="10/12/2026"))])
        self.assertEqual(j["lotes"][0]["saldo_kg"], 1000.0)

    def test_dato_fijo_distinto_se_avisa_y_se_conserva_el_primero(self):
        a = rc.leer_pestana(pestana([fila("11398", fecha="11/12/2026")], hora_inicio="14/12/2026"))
        b = rc.leer_pestana(pestana([fila("11398", fecha="11/12/2025")], hora_inicio="16/12/2026"))
        j = rc.juntar([a, b])
        self.assertEqual(j["lotes"][0]["fecha_ingreso"], date(2026, 12, 11))
        self.assertEqual(len([a for a in j["avisos"] if "fecha de ingreso" in a]), 1)

    def test_saldo_sin_kg_se_avisa(self):
        j = rc.juntar([rc.leer_pestana(pestana([fila("7", estado="SALDO")], hora_inicio="10/12/2026"))])
        self.assertIsNone(j["lotes"][0]["saldo_kg"])
        self.assertTrue(any("7" in a for a in j["avisos"]))


class DeQueCampanaEs(unittest.TestCase):
    import maracuya as _m
    R = [{"lote_numero": 1, "fecha_ingreso": "2026-12-11"}, {"lote_numero": 2, "fecha_ingreso": "2026-09-01"}, {"lote_numero": 3, "fecha_ingreso": None}]

    def test_campana_abierta_incluye_todo_lo_de_la_hoja(self):
        r = self._m._recepcion_de_campana(self.R, date(2026, 12, 14), None, date(2026, 12, 17))
        self.assertEqual([x["lote_numero"] for x in r], [1, 2, 3])

    def test_campana_finalizada_solo_lo_que_llego_en_sus_fechas(self):
        r = self._m._recepcion_de_campana(self.R, date(2026, 1, 19), date(2026, 9, 11), date(2026, 12, 17))
        self.assertEqual([x["lote_numero"] for x in r], [2])


class EnElDashboard(unittest.TestCase):
    LIM = {"primera": "2026-12-01", "ultima": "2026-12-16", "hoy": "2026-12-17"}

    def rec(self, n, estado, saldo, fecha="2026-12-12", **extra):
        d = {"lote_numero": n, "proveedor": "AGRO SAC", "procedencia": "HUARMEY", "fecha_ingreso": fecha, "brix_recepcion": 10.0,
             "peso_neto_kg": 1000.0, "estado": estado, "ubicacion": "PATIO", "saldo_kg": saldo}
        d.update(extra)
        return d

    def test_sin_hoja_no_hay_stock(self):
        r = md.armar_lotes([], date(2026, 12, 1), date(2026, 12, 16), self.LIM)
        self.assertFalse(r["stock"]["hay"])

    def test_stock_con_lotes_en_espera_y_saldo_y_dias(self):
        rec = [self.rec(1, "EN ESPERA", 1000.0), self.rec(2, "SALDO", 400.0, fecha="2026-12-10"), self.rec(3, "FINALIZÓ", 0.0)]
        r = md.armar_lotes([], date(2026, 12, 1), date(2026, 12, 16), self.LIM, rec, date(2026, 12, 17))
        s = r["stock"]
        self.assertTrue(s["hay"])
        self.assertEqual((s["kg"], s["lotes"]), (1400.0, 2))
        self.assertEqual([x["numero"] for x in s["lotes_planta"]], [2, 1])          # el más antiguo primero
        self.assertEqual(s["lotes_planta"][0]["dias"], 7)

    def test_los_lotes_de_la_hoja_sin_corrida_cuentan_como_recibidos(self):
        rec = [self.rec(1, "EN ESPERA", 1000.0)]
        r = md.armar_lotes([], date(2026, 12, 1), date(2026, 12, 16), self.LIM, rec, date(2026, 12, 17))
        self.assertEqual(r["recibida"]["lotes"], 1)
        self.assertEqual(r["recibida"]["kg"], 1000.0)
        self.assertIsNone(r["recibida"]["dscto_pct"])

    def test_un_lote_ya_en_corrida_no_se_cuenta_dos_veces(self):
        from tests.test_maracuya_dashboard import lote
        r = md.armar_lotes([lote(1, "2026-12-12", neto=1000, con=950)], date(2026, 12, 1), date(2026, 12, 16), self.LIM,
                           [self.rec(1, "SALDO", 300.0)], date(2026, 12, 17))
        self.assertEqual(r["recibida"]["lotes"], 1)
        self.assertEqual(r["stock"]["kg"], 300.0)


class HojaDeBrix(unittest.TestCase):
    def test_el_brix_pulpeado_es_el_brix_de_linea(self):
        filas = [["LOTE NISIRA", "PROVEEDOR", "BRIX RECEPCIÓN", "BRIX PULPEADO", "MALLAS"],
                 ["11542", "A", "10.49", "11.7", "182"], ["11555", "B", "11.90", "", "77"], ["", "total", "", "", ""]]
        self.assertEqual(rc.leer_brix(filas), {11542: (10.49, 11.7), 11555: (11.9, None)})
        self.assertEqual(rc.leer_brix([["otra", "hoja"]]), {})


if __name__ == "__main__":
    unittest.main()
