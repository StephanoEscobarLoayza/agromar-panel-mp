"""Reglas de las campañas (campanas.py): estado según la fecha, nombre a partir de las fechas y cruces entre campañas de una fruta."""
import unittest
from datetime import date

from fastapi import HTTPException

import campanas as c


def camp(id_, fruta, ini, fin=None):
    return {"id": id_, "fruta": fruta, "inicio": ini, "fin": fin}


class Estado(unittest.TestCase):
    def test_proxima_en_curso_y_finalizada(self):
        ini, fin = date(2026, 12, 14), date(2027, 3, 20)
        self.assertEqual(c.estado(ini, fin, date(2026, 12, 13)), "proxima")
        self.assertEqual(c.estado(ini, fin, date(2026, 12, 14)), "en_curso")
        self.assertEqual(c.estado(ini, fin, date(2027, 3, 20)), "en_curso")        # el último día todavía cuenta
        self.assertEqual(c.estado(ini, fin, date(2027, 3, 21)), "finalizada")

    def test_sin_fin_siempre_sigue_abierta(self):
        self.assertEqual(c.estado(date(2026, 1, 1), None, date(2030, 1, 1)), "en_curso")


class Etiqueta(unittest.TestCase):
    def test_nombres_por_fechas(self):
        self.assertEqual(c.etiqueta(date(2026, 1, 19), date(2026, 9, 11)), "Ene – Set 2026")
        self.assertEqual(c.etiqueta(date(2026, 12, 14), date(2027, 3, 20)), "Dic 2026 – Mar 2027")
        self.assertEqual(c.etiqueta(date(2026, 12, 14), None), "Desde dic 2026")
        self.assertEqual(c.etiqueta(date(2026, 5, 2), date(2026, 5, 30)), "May 2026")

    def test_fecha_corta_con_dia_de_la_semana(self):
        self.assertEqual(c.fecha_corta(date(2026, 12, 14)), "lun 14 dic")


class LeerFecha(unittest.TestCase):
    def test_acepta_fechas_validas(self):
        self.assertEqual(c.leer_fecha("2026-12-14", "Inicio"), date(2026, 12, 14))

    def test_rechaza_basura_y_fechas_absurdas(self):
        for malo in ["", None, "ayer", "14/12/2026", "2026-13-01", "1999-01-01", "2200-01-01"]:
            with self.assertRaises(HTTPException) as e:
                c.leer_fecha(malo, "Inicio")
            self.assertEqual(e.exception.status_code, 400)


class Cruces(unittest.TestCase):
    LISTA = [camp(1, "maracuya", date(2026, 1, 19), date(2026, 9, 11)), camp(2, "naranja", date(2026, 7, 1))]

    def test_despues_de_la_anterior_no_se_cruza(self):
        c.validar_sin_cruces(self.LISTA, "maracuya", date(2026, 9, 12), None)

    def test_el_mismo_dia_que_termina_la_anterior_si_se_cruza(self):
        with self.assertRaises(HTTPException) as e:
            c.validar_sin_cruces(self.LISTA, "maracuya", date(2026, 9, 11), None)
        self.assertEqual(e.exception.status_code, 409)
        self.assertIn("Se cruza", e.exception.detail)

    def test_una_abierta_bloquea_otra_abierta_de_la_misma_fruta(self):
        with self.assertRaises(HTTPException) as e:
            c.validar_sin_cruces(self.LISTA, "naranja", date(2027, 1, 1), None)
        self.assertIn("Finalícela primero", e.exception.detail)

    def test_otra_fruta_no_molesta(self):
        c.validar_sin_cruces(self.LISTA, "maracuya", date(2026, 10, 1), None)
        c.validar_sin_cruces([camp(1, "naranja", date(2026, 7, 1))], "maracuya", date(2026, 7, 1), None)

    def test_una_campana_nueva_no_puede_envolver_a_una_vieja(self):
        with self.assertRaises(HTTPException):
            c.validar_sin_cruces(self.LISTA, "maracuya", date(2025, 12, 1), date(2026, 2, 1))        # termina dentro de la vieja
        with self.assertRaises(HTTPException):
            c.validar_sin_cruces(self.LISTA, "maracuya", date(2025, 12, 1), None)                     # abierta: la envuelve

    def test_se_puede_ignorar_la_propia_al_editarla(self):
        c.validar_sin_cruces(self.LISTA, "maracuya", date(2026, 2, 1), date(2026, 9, 1), ignorar_id=1)


class Relevo(unittest.TestCase):
    """Abrir una campaña nueva cerrando la actual en el mismo paso: la actual termina el día anterior."""
    HOY = date(2026, 12, 10)
    ACTUAL = camp(1, "naranja", date(2026, 7, 1))

    def test_la_actual_termina_el_dia_anterior_al_inicio_de_la_nueva(self):
        self.assertEqual(c.fin_por_relevo(self.ACTUAL, date(2026, 12, 4), date(2027, 1, 1), self.HOY), date(2026, 12, 31))

    def test_puede_empezar_el_dia_despues_de_la_ultima_corrida(self):
        self.assertEqual(c.fin_por_relevo(self.ACTUAL, date(2026, 12, 4), date(2026, 12, 5), self.HOY), date(2026, 12, 4))

    def test_no_puede_empezar_antes_de_que_terminen_sus_corridas(self):
        with self.assertRaises(HTTPException) as e:
            c.fin_por_relevo(self.ACTUAL, date(2026, 12, 4), date(2026, 12, 4), self.HOY)
        self.assertEqual(e.exception.status_code, 409)
        self.assertIn("vie 4 dic", e.exception.detail)
        self.assertIn("sáb 5 dic", e.exception.detail)

    def test_no_puede_empezar_el_mismo_dia_o_antes_que_la_actual(self):
        with self.assertRaises(HTTPException) as e:
            c.fin_por_relevo(self.ACTUAL, None, date(2026, 7, 1), self.HOY)
        self.assertEqual(e.exception.status_code, 400)

    def test_sin_corridas_solo_cuenta_su_inicio(self):
        self.assertEqual(c.fin_por_relevo(self.ACTUAL, None, date(2026, 7, 2), self.HOY), date(2026, 7, 1))

    def test_una_que_todavia_no_empieza_no_se_cierra_hay_que_cambiarle_la_fecha(self):
        futura = camp(2, "maracuya", date(2026, 12, 14))
        with self.assertRaises(HTTPException) as e:
            c.fin_por_relevo(futura, None, date(2027, 1, 1), self.HOY)
        self.assertEqual(e.exception.status_code, 409)
        self.assertIn("cambie su fecha", e.exception.detail)


class Rutas(unittest.TestCase):
    def test_las_rutas_estan_y_la_de_datos_va_sin_cache(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        class Motor:                                  # sin base de datos: el script de datos debe responder igual con `null`
            def begin(self):
                raise RuntimeError("sin base")

            connect = begin

        router = c.crear_router(Motor())
        app = FastAPI()
        app.include_router(router)
        rutas = {r.path for r in router.routes}
        for ruta in ["/campanas-datos.js", "/api/campanas", "/api/campanas/{campana_id}/finalizar", "/api/campanas/{campana_id}/reabrir",
                     "/api/campanas/{campana_id}/inicio", "/api/campanas/{campana_id}"]:
            self.assertIn(ruta, rutas)
        r = TestClient(app).get("/campanas-datos.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.text.strip(), "window.CAMPANAS_DATOS=null;")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("javascript", r.headers["content-type"])


if __name__ == "__main__":
    unittest.main()
