import gzip
import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import copia_diaria


class Motor:
    """Un motor de mentira con una tabla «lotes»: cuenta cuántas veces se consultó la base."""
    def __init__(self):
        self.consultas = 0

    @contextmanager
    def begin(self):
        yield self

    def execute(self, sentencia):
        self.consultas += 1
        sql = str(sentencia)
        if "pg_tables" in sql:
            return [SimpleNamespace(tablename="lotes")]
        if "public." in sql:
            return [SimpleNamespace(_mapping={"numero": 11581, "kg": 13112.5, "fecha": date(2026, 12, 29)})]
        return []


class CopiaDiaria(unittest.TestCase):
    def test_guarda_los_datos_una_sola_vez_al_dia(self):
        with tempfile.TemporaryDirectory() as d:
            motor, carpeta = Motor(), Path(d) / "diarios"
            archivo = copia_diaria.hacer_copia(motor, carpeta, date(2026, 12, 30))
            self.assertEqual(archivo.name, "datos-2026-12-30.json.gz")
            with gzip.open(archivo, "rt", encoding="utf-8") as f:
                datos = json.load(f)
            self.assertEqual(datos["tablas"]["lotes"], [{"numero": 11581, "kg": 13112.5, "fecha": "2026-12-29"}])
            hechas = motor.consultas
            self.assertIsNone(copia_diaria.hacer_copia(motor, carpeta, date(2026, 12, 30)))
            self.assertEqual(motor.consultas, hechas)
            self.assertEqual([p.name for p in carpeta.iterdir()], [archivo.name])

    def test_conserva_solo_las_30_mas_recientes(self):
        with tempfile.TemporaryDirectory() as d:
            carpeta = Path(d)
            for i in range(35):
                copia_diaria.hacer_copia(Motor(), carpeta, date(2026, 12, 1) + timedelta(days=i))
            nombres = sorted(p.name for p in carpeta.iterdir())
            self.assertEqual(len(nombres), 30)
            self.assertEqual(nombres[0], "datos-2026-12-06.json.gz")


if __name__ == "__main__":
    unittest.main()
