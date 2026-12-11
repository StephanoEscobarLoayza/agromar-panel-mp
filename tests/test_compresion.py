"""Compresión gzip del panel: comprime el texto completo y nunca un Range, una respuesta parcial, una descarga ni un binario."""
import gzip
import tempfile
import unittest
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import FileResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from compresion import GZipSoloTexto

TEXTO = ("<!doctype html><html><body>" + "tablero de planta · ñandú " * 400 + "</body></html>").encode("utf-8")


class Compresion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pagina = Path(cls._tmp.name) / "pagina.html"
        cls.pagina.write_bytes(TEXTO)

        async def estatica(request):
            return FileResponse(cls.pagina, media_type="text/html")

        async def texto(request):
            return Response(TEXTO, media_type="text/html; charset=utf-8")

        async def json_(request):
            return Response(b'{"a": "' + b"x" * 3000 + b'"}', media_type="application/json")

        async def imagen(request):
            return Response(b"\xff\xd8" + b"a" * 5000, media_type="image/jpeg")

        async def descarga(request):
            return Response(b"PK" + b"b" * 5000, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="x.csv"'})

        async def chica(request):
            return Response(b"hola", media_type="text/plain")

        app = Starlette(routes=[Route("/estatica", estatica), Route("/texto", texto), Route("/json", json_),
                                Route("/imagen", imagen), Route("/descarga", descarga), Route("/chica", chica)])
        app.add_middleware(GZipSoloTexto, minimum_size=1024, compresslevel=5)
        cls.cliente = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def pedir(self, ruta, **cabeceras):
        return self.cliente.get(ruta, headers={"Accept-Encoding": "gzip, deflate, br, zstd", **cabeceras})

    def test_el_texto_completo_se_comprime(self):
        for ruta in ("/texto", "/estatica", "/json"):
            r = self.pedir(ruta)
            self.assertEqual(r.headers.get("content-encoding"), "gzip", ruta)
            self.assertEqual(r.status_code, 200, ruta)
            self.assertIn("accept-encoding", r.headers.get("vary", "").lower(), ruta)
        self.assertEqual(self.pedir("/estatica").content, TEXTO)      # el cliente descomprime solo: el contenido llega idéntico

    def test_una_peticion_con_range_nunca_se_comprime(self):
        """El caso de la página ilegible: el trozo pedido debe llegar plano y exacto, con su Content-Range."""
        for rango, (a, b) in (("bytes=100-199", (100, 199)), ("bytes=1000-", (1000, len(TEXTO) - 1)), ("bytes=0-0", (0, 0))):
            r = self.pedir("/estatica", Range=rango)
            self.assertEqual(r.status_code, 206, rango)
            self.assertIsNone(r.headers.get("content-encoding"), rango)
            self.assertEqual(r.headers["content-range"], f"bytes {a}-{b}/{len(TEXTO)}", rango)
            self.assertEqual(r.content, TEXTO[a:b + 1], rango)

    def test_una_respuesta_206_o_con_content_range_no_se_comprime(self):
        # aunque no hubiera Range en la petición, el servidor no debe comprimir lo que ya es un trozo
        from starlette.datastructures import Headers
        from compresion import se_comprime
        self.assertFalse(se_comprime(206, Headers({"content-type": "text/html"})))
        self.assertFalse(se_comprime(200, Headers({"content-type": "text/html", "content-range": "bytes 0-9/10"})))
        self.assertTrue(se_comprime(200, Headers({"content-type": "text/html; charset=utf-8"})))

    def test_binarios_y_descargas_no_se_comprimen(self):
        for ruta in ("/imagen", "/descarga"):
            r = self.pedir(ruta)
            self.assertEqual(r.status_code, 200, ruta)
            self.assertIsNone(r.headers.get("content-encoding"), ruta)

    def test_lo_pequeño_y_lo_que_no_acepta_gzip_pasa_igual(self):
        self.assertIsNone(self.pedir("/chica").headers.get("content-encoding"))
        r = self.cliente.get("/texto", headers={"Accept-Encoding": "identity"})
        self.assertIsNone(r.headers.get("content-encoding"))
        self.assertEqual(r.content, TEXTO)

    def test_lo_que_se_envia_es_gzip_valido(self):
        # sin ayuda del cliente: pedir el cuerpo crudo y descomprimirlo a mano
        with self.cliente.stream("GET", "/texto", headers={"Accept-Encoding": "gzip"}) as r:
            crudo = b"".join(r.iter_raw())
            self.assertEqual(r.headers["content-encoding"], "gzip")
        self.assertEqual(gzip.decompress(crudo), TEXTO)
        self.assertLess(len(crudo), len(TEXTO) // 4)


if __name__ == "__main__":
    unittest.main()
