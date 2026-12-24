"""Pruebas de la lista de productos de una corrida (maracuya_productos.py): las validaciones no necesitan base de datos."""
import unittest

from fastapi import HTTPException

import maracuya_productos as mp


def valida(**campos):
    return mp._validar(mp.DatosProducto(**campos))


def rechaza(**campos):
    with unittest.TestCase().assertRaises(HTTPException) as cm:
        valida(**campos)
    return cm.exception.detail


class Validaciones(unittest.TestCase):
    def test_los_kilos_salen_de_tambores_por_peso(self):
        d = valida(producto=" Jugo Concentrado Congelado Maracuyá Convencional ", tambores=9, peso_tambor_kg=250)
        self.assertEqual((d["producto"], d["pt_kg"], d["cuenta_como_pt"]), ("Jugo Concentrado Congelado Maracuyá Convencional", 2250.0, True))

    def test_un_tambor_a_medio_llenar(self):
        self.assertEqual(valida(producto="X", tambores=3.5, peso_tambor_kg=250)["pt_kg"], 875.0)

    def test_los_kilos_escritos_mandan(self):
        self.assertEqual(valida(producto="Saldo", tambores=1, peso_tambor_kg=250, pt_kg=220, cuenta_como_pt=False)["pt_kg"], 220.0)

    def test_el_aroma_puede_ir_solo_con_tambores(self):
        d = valida(producto="Cilindro de aroma", tambores=1, cuenta_como_pt=False)
        self.assertIsNone(d["pt_kg"])
        self.assertFalse(d["cuenta_como_pt"])

    def test_sin_nombre_o_sin_cantidad_se_rechaza(self):
        self.assertIn("nombre", rechaza(producto="  ", tambores=1))
        self.assertIn("al menos", rechaza(producto="Enjuague"))
        self.assertIn("entre 0", rechaza(producto="X", tambores=-1))
        self.assertIn("entre 0", rechaza(producto="X", pt_kg=9e9))


if __name__ == "__main__":
    unittest.main()
