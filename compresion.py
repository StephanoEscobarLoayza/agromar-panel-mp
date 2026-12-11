"""Compresión gzip del panel, solo donde es segura.

El panel se abre con conexiones lentas e inestables (Wi-Fi débil, enlace público), así que conviene comprimir las páginas, los
estilos, los scripts y el JSON. Pero la compresión de Starlette comprime TODO lo que pasa, y eso rompe tres cosas:

* **Peticiones con `Range`.** Cuando una descarga se corta, el navegador guarda lo que llegó y, la siguiente vez, pide solo el
  resto (`Range: bytes=N-`). Si ese trozo viaja comprimido, el navegador lo pega detrás de lo ya guardado SIN descomprimir y la
  página aparece con la cabecera bien y el cuerpo convertido en caracteres ilegibles. Como la entrada de caché queda completa y
  se revalida con el mismo ETag, el defecto se queda hasta forzar la recarga. Por eso aquí una petición con `Range` nunca se
  comprime, ni tampoco ninguna respuesta parcial (206).
* **Descargas** (PDF, Excel): ya vienen comprimidos y el navegador pierde el tamaño total para su barra de progreso.
* **Imágenes y otros binarios**: gastan CPU sin ganar nada.
"""
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware, GZipResponder

_TIPOS_COMPRIMIBLES = {"application/json", "application/javascript", "application/xml", "image/svg+xml"}


def se_comprime(estado: int, cabeceras: Headers) -> bool:
    """¿Esta respuesta puede salir comprimida? Solo texto completo (no parcial, no descarga)."""
    if estado == 206 or "content-range" in cabeceras or "content-disposition" in cabeceras:
        return False
    tipo = cabeceras.get("content-type", "").split(";")[0].strip().lower()
    return tipo.startswith("text/") or tipo in _TIPOS_COMPRIMIBLES


class _ResponderDeTexto(GZipResponder):
    async def send_with_compression(self, message):
        await super().send_with_compression(message)
        if message["type"] == "http.response.start" and not se_comprime(message["status"], Headers(raw=message["headers"])):
            self.content_encoding_set = True   # el resto de la respuesta pasa tal cual, sin comprimir


class GZipSoloTexto(GZipMiddleware):
    """Como `GZipMiddleware`, pero nunca comprime peticiones con `Range` ni respuestas que no sean texto completo."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            cabeceras = Headers(scope=scope)
            if "gzip" in cabeceras.get("accept-encoding", "") and "range" not in cabeceras:
                await _ResponderDeTexto(self.app, self.minimum_size, compresslevel=self.compresslevel)(scope, receive, send)
                return
        await self.app(scope, receive, send)
