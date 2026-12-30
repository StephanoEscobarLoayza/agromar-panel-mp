"""
API del panel de cuadre - Agromar. Sirve tanto los endpoints JSON (/api/...)
como las páginas estáticas del front-end (carpeta web/), en un solo servicio
con una sola URL para compartir.

Correr local:
    pip install -r requirements.txt
    python -m uvicorn api:app --reload --port 8000
"""
import asyncio
import hashlib
import hmac
import logging
import os
import asyncio
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Response, Request
from fastapi.responses import JSONResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from compresion import GZipSoloTexto
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError

from db import crear_motor
from sync_lotes import sincronizar_lotes
import copia_diaria
import dashboard
from reporte_base import ahora_peru
from reporte_corrida import generar_reporte_pdf
from reporte_periodo import generar_reporte_periodo_pdf
from reporte_stock import generar_reporte_stock_pdf
from reporte_trazabilidad import generar_trazabilidad_xlsx, generar_trazabilidad_grupo_xlsx
from reporte_paradas import generar_paradas_periodo_xlsx
from subproductos import crear_router as crear_router_subproductos
from repartir import crear_router as crear_router_repartir
from maracuya import crear_router as crear_router_maracuya
from campanas import crear_router as crear_router_campanas

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

DATABASE_URL = os.environ.get("DATABASE_URL_POOLED") or os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("Falta DATABASE_URL o DATABASE_URL_POOLED en .env")

engine = crear_motor(DATABASE_URL, pool_pre_ping=True, pool_recycle=240)

# La documentación automática (/docs, /redoc, /openapi.json) queda apagada: describe todos los endpoints y no la necesita el usuario.
# Tampoco hay CORS: las páginas y la API salen del mismo servicio, así que ningún otro sitio debe poder llamarla desde un navegador.
app = FastAPI(title="Panel de cuadre - Agromar", docs_url=None, redoc_url=None, openapi_url=None)
_log = logging.getLogger("panel")

# ---------------------------------------------------------------------------
# autenticación - una sola contraseña compartida para todo el equipo.
# Se activa SOLO si están seteadas APP_PASSWORD y APP_SESSION_SECRET (env vars
# del entorno). Si no están, la app funciona sin login como antes - así se puede
# desplegar el código sin dejar a nadie afuera hasta decidir prender el candado.
# ---------------------------------------------------------------------------
APP_USER = (os.environ.get("APP_USER") or "").strip()
APP_PASSWORD = (os.environ.get("APP_PASSWORD") or "").strip()
_SESSION_SECRET = (os.environ.get("APP_SESSION_SECRET") or "").strip()
AUTH_ON = bool(APP_USER and APP_PASSWORD and _SESSION_SECRET)
_COOKIE_NAME = "agromar_auth"
# sin max_age: cookie de sesión - se borra sola al cerrar el navegador, así
# que pide login de nuevo cada vez que se vuelve a abrir (no "recordarme").
_COOKIE_SECURE = os.environ.get("APP_INSECURE_COOKIE") != "1"  # =1 solo para probar en http local
# rutas visibles sin login (para que la pantalla de login cargue y pueda enviar)
_RUTAS_LIBRES = {"/login.html", "/login-bg.jpg", "/login-bg-mobile.jpg", "/api/login", "/api/sesion", "/style.css", "/app.js", "/favicon.svg"}


_SESION_HORAS = 24            # una sesión vale 24 horas como máximo, aunque no se cierre el navegador
_sesiones_cerradas = set()    # firmas de sesiones cerradas a mano (se vacía al reiniciar el servidor)


def _firma(exp: int, azar: str) -> str:
    return hmac.new(_SESSION_SECRET.encode(), f"agromar-ok:{exp}:{azar}".encode(), hashlib.sha256).hexdigest()


def _token_sesion() -> str:
    """Token con vencimiento: «<expira>.<azar>.<firma>». El valor al azar hace que cada inicio de sesión genere uno distinto,
    de modo que cerrar una sesión no cierra la de otra persona."""
    exp = int(time.time()) + _SESION_HORAS * 3600
    azar = secrets.token_hex(8)
    return f"{exp}.{azar}.{_firma(exp, azar)}"


def _sesion_valida(token: str) -> bool:
    try:
        exp_txt, azar, firma = token.split(".", 2)
        exp = int(exp_txt)
    except (ValueError, AttributeError):
        return False
    return exp > time.time() and hmac.compare_digest(firma, _firma(exp, azar)) and firma not in _sesiones_cerradas


# Seguridad básica del navegador: nada de incrustar la página en otro sitio, nada de adivinar tipos de archivo y solo se
# cargan scripts, estilos e imágenes propios (más las tipografías de Google Fonts). Los scripts y estilos en línea están
# permitidos porque las páginas los usan.
_CABECERAS_SEGURIDAD = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
}


@app.middleware("http")
async def _cabeceras_seguridad(request, call_next):
    response = await call_next(request)
    for k, v in _CABECERAS_SEGURIDAD.items():
        response.headers.setdefault(k, v)
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


@app.middleware("http")
async def _guardia_auth(request, call_next):
    if not AUTH_ON:
        return await call_next(request)
    path = request.url.path
    if path in _RUTAS_LIBRES:
        return await call_next(request)
    if _sesion_valida(request.cookies.get(_COOKIE_NAME, "")):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "No autenticado"}, status_code=401)
    return RedirectResponse(url="/login.html", status_code=303)


@app.middleware("http")
async def _sin_cache_html(request, call_next):
    """Las páginas .html se sirven por StaticFiles sin ningún header de
    cache explícito (a diferencia de /style.css y /app.js, que ya
    forzaban no-cache) - un navegador (sobre todo en tablet/celular) puede
    quedarse con una copia vieja de una página entera, incluido su <script>
    inline, y mostrar comportamiento desactualizado sin que nadie lo note."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith(".html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class LoginPayload(BaseModel):
    usuario: str = ""
    password: str


@app.get("/api/sesion")
def estado_sesion():
    return {"auth": AUTH_ON}


_INTENTOS_MAX, _INTENTOS_VENTANA = 5, 600       # 5 intentos fallidos por dirección cada 10 minutos
_intentos_fallidos = defaultdict(deque)


def _cliente(request: Request) -> str:
    """Dirección del visitante; detrás del túnel llega en X-Forwarded-For."""
    adelante = request.headers.get("x-forwarded-for", "")
    return adelante.split(",")[0].strip() or (request.client.host if request.client else "desconocido")


@app.post("/api/login")
def login(p: LoginPayload, request: Request):
    if not AUTH_ON:
        return {"ok": True}
    quien, ahora = _cliente(request), time.time()
    fallos = _intentos_fallidos[quien]
    while fallos and ahora - fallos[0] > _INTENTOS_VENTANA:
        fallos.popleft()
    if len(fallos) >= _INTENTOS_MAX:
        espera = int((_INTENTOS_VENTANA - (ahora - fallos[0])) // 60) + 1
        raise HTTPException(status_code=429, detail=f"Demasiados intentos fallidos. Espere {espera} minuto(s) antes de volver a intentar.")
    ok_usuario = hmac.compare_digest(p.usuario.strip(), APP_USER)
    ok_clave = hmac.compare_digest(p.password.strip(), APP_PASSWORD)
    if not (ok_usuario and ok_clave):
        fallos.append(ahora)
        time.sleep(0.6)                              # frena el tanteo de contraseñas
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    _intentos_fallidos.pop(quien, None)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        _COOKIE_NAME, _token_sesion(),
        httponly=True, samesite="lax", secure=_COOKIE_SECURE, path="/",
    )
    return resp


@app.post("/api/logout")
def logout(request: Request):
    token = request.cookies.get(_COOKIE_NAME, "")
    if token.count(".") == 2:
        _sesiones_cerradas.add(token.rsplit(".", 1)[1])     # esa sesión deja de valer aunque alguien conserve la cookie
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(_COOKIE_NAME, path="/")
    return resp


MENSAJE_SIN_BD = ("Se perdió la conexión con la base de datos por un momento. Intente de nuevo en unos segundos; "
                  "si estaba guardando, revise primero si el registro ya quedó.")
_CABECERAS_REINTENTO = {"Retry-After": "2", "X-Reintentable": "1"}


def _es_error_de_conexion(e: Exception) -> bool:
    """La base (Neon) cortó la conexión o no respondió: no es culpa del dato que se mandó, basta con volver a intentar."""
    return isinstance(e, (OperationalError, InterfaceError)) or bool(getattr(e, "connection_invalidated", False))


def _error_http(e: Exception) -> HTTPException:
    """Traduce un error de la base de datos a un mensaje claro para el usuario. Las reglas escritas a propósito en la base
    (como «el lote solo tiene X kg de saldo») ya vienen en español y se muestran tal cual; los demás errores se anotan en el
    registro del servidor y al usuario solo se le dice qué tipo de problema fue."""
    if _es_error_de_conexion(e):
        _log.error("Conexión con la base de datos perdida: %s", str(e).split("\n")[0][:200])
        return HTTPException(status_code=503, detail=MENSAJE_SIN_BD, headers=_CABECERAS_REINTENTO)
    orig = getattr(e, "orig", None) or e
    codigo = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None) or ""
    mensaje = ""
    arg0 = orig.args[0] if getattr(orig, "args", None) else None
    if isinstance(arg0, dict):                          # pg8000 entrega el error como diccionario
        codigo, mensaje = codigo or arg0.get("C", ""), arg0.get("M", "")
    if not mensaje:
        diag = getattr(orig, "diag", None)
        mensaje = getattr(diag, "message_primary", None) or str(orig).split("\n")[0]
    if codigo == "P0001":
        return HTTPException(status_code=400, detail=mensaje)
    amigables = {
        "23505": (409, "Ya existe un registro con esos mismos datos."),
        "23503": (409, "El dato hace referencia a un registro que no existe, o no se puede eliminar porque está en uso."),
        "23502": (400, "Falta completar un dato obligatorio."),
        "23514": (400, "Algún dato está fuera de lo permitido. Revise los valores ingresados."),
        "22007": (400, "La fecha u hora ingresada no es válida."),
        "22008": (400, "La fecha u hora ingresada no es válida."),
        "22P02": (400, "Un dato no tiene el formato correcto."),
        "22003": (400, "Un número está fuera del rango permitido."),
        "22001": (400, "Un texto es demasiado largo."),
    }
    if codigo in amigables:
        estado, texto = amigables[codigo]
        _log.warning("Dato rechazado (%s): %s", codigo, mensaje)
        return HTTPException(status_code=estado, detail=texto)
    _log.error("Error inesperado de la base de datos (%s): %s", codigo or "sin código", mensaje)
    return HTTPException(status_code=500, detail="No se pudo completar la operación. Intente nuevamente; si el problema continúa, avise al administrador.")


def rows(result):
    return [dict(r._mapping) for r in result]


def _pedir_confirmacion(mensaje: str) -> JSONResponse:
    """409 que la pantalla convierte en «¿Registrarlo de todos modos?»: el dato parece repetido o se cruza con otro. Si la
    persona confirma, la pantalla repite el envío con `forzar: true`."""
    return JSONResponse(status_code=409, content={"detail": mensaje, "requiere_confirmacion": True})


def _instante(texto, campo: str) -> datetime:
    """Fecha y hora escritas como «2026-11-03T13:53» (hora local de la planta, tal cual las manda el navegador)."""
    try:
        return datetime.fromisoformat(str(texto))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"La {campo} no es válida.")


def _hm(valor) -> str:
    return valor.strftime("%d/%m %H:%M") if isinstance(valor, datetime) else "—"


def one(result):
    row = result.fetchone()
    return dict(row._mapping) if row else None


# ---------------------------------------------------------------------------
# lotes
# ---------------------------------------------------------------------------
# Campaña elegida en pantalla (ver web/campanas.js): las pantallas mandan sus fechas (camp_desde / camp_hasta, ambas opcionales) y
# aquí solo se leen los datos de esa campaña. Sin fechas todo sigue como siempre.
def _ventana_campana(camp_desde: Optional[str], camp_hasta: Optional[str]):
    try:
        d = datetime.strptime(camp_desde, "%Y-%m-%d").date() if camp_desde else None
        h = datetime.strptime(camp_hasta, "%Y-%m-%d").date() if camp_hasta else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas de campaña no válidas. Utilice el formato AAAA-MM-DD.")
    return d, h


def _sql_campana(columna: str) -> str:
    """Condición «la fecha cae dentro de la campaña» (usa los parámetros :cd y :ch; vacíos = sin límite)."""
    return (f"{columna} >= COALESCE(CAST(:cd AS date), DATE '0001-01-01') "
            f"AND {columna} < COALESCE(CAST(:ch AS date) + 1, DATE '9999-12-31')")


@app.get("/api/lotes")
def listar_lotes(q: Optional[str] = None, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
    cd, ch = _ventana_campana(camp_desde, camp_hasta)
    # de otra campaña solo se ven los lotes que todavía tienen saldo en planta
    de_la_campana = f"(({_sql_campana('fecha_ingreso')}) OR kg_saldo > 0.01)" if (cd or ch) else "TRUE"
    with engine.connect() as conn:
        if q:
            result = conn.execute(
                text(
                    """
                    SELECT * FROM v_saldo_lotes
                    WHERE (CAST(numero AS TEXT) ILIKE :q OR proveedor ILIKE :q OR procedencia ILIKE :q) AND """ + de_la_campana + """
                    ORDER BY numero DESC
                    """
                ),
                {"q": f"%{q}%", "cd": cd, "ch": ch},
            )
        else:
            result = conn.execute(text(f"SELECT * FROM v_saldo_lotes WHERE {de_la_campana} ORDER BY numero DESC"), {"cd": cd, "ch": ch})
        return rows(result)


@app.get("/api/lotes/reporte-stock.pdf")
def reporte_stock_pdf():
    """Foto en PDF del stock que el sistema calcula en vivo (Silo + Bines) -
    no es un conteo físico, es exactamente lo que ya muestra v_saldo_lotes.
    Solo cuenta lotes "EN PROCESO" o "EN ESPERA" (mismo criterio que el
    Sugeridor de mezcla) - un lote "PROCESADO" con algo de saldo casi
    siempre es ruido de medición de Trazabilidad, no MP real disponible.
    Esto también aplica a los lotes derivados (PRE CC): uno ya consumido
    del todo no es stock disponible, así que no sale acá - esa información
    (qué se consumió y en qué corrida) va en el reporte de esa corrida, no
    en la foto general de stock."""
    with engine.connect() as conn:
        lotes = rows(conn.execute(text(
            """
            SELECT numero, proveedor, tipo_almacen, fecha_ingreso, estado_actual, kg_saldo, kg_consumidos, bines_saldo, peso_neto_kg
            FROM v_saldo_lotes
            WHERE kg_saldo > 0 AND UPPER(TRIM(estado_actual)) IN ('EN PROCESO', 'EN ESPERA')
            ORDER BY tipo_almacen, fecha_ingreso ASC, numero ASC
            """
        )))
    pdf_bytes = generar_reporte_stock_pdf(lotes)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="stock-materia-prima.pdf"',
            "Cache-Control": "no-store",
        },
    )


MAX_BINES_AJUSTE = 2  # en planta siempre entran 2 lotes de bines a la vez sobre el silo


def _lote_a_dict(l):
    return {
        "numero": l["numero"],
        "proveedor": l["proveedor"],
        "fecha_ingreso": l["fecha_ingreso"],
        "tipo_almacen": l["tipo_almacen"],
        "brix_lote": float(l["brix_recepcion"]),
        "acidez_lote": float(l["acidez"]),
        "ratio_lote": float(l["ratio"]) if l["ratio"] is not None else None,
        "kg_disponible": float(l["kg_saldo"]),
    }


def _paso_mezcla(l, kg_usado, es_parcial, kg_acum, brix_pond, acidez_pond):
    brix_mezcla = brix_pond / kg_acum
    acidez_mezcla = acidez_pond / kg_acum
    ratio_mezcla = brix_mezcla / acidez_mezcla if acidez_mezcla > 0 else None
    paso = _lote_a_dict(l)
    paso.update({
        "kg_usado": round(kg_usado, 2),
        "es_parcial": es_parcial,
        "kg_acumulado": round(kg_acum, 2),
        "brix_mezcla": round(brix_mezcla, 2),
        "acidez_mezcla": round(acidez_mezcla, 3),
        "ratio_mezcla": round(ratio_mezcla, 2) if ratio_mezcla is not None else None,
    })
    return paso


def _ajustar_con_bines(bines, kg_acum, brix_pond, acidez_pond, brix_min, ratio_min, acidez_max, max_bines=MAX_BINES_AJUSTE):
    """Agrega hasta max_bines lotes de bines COMPLETOS (nunca corta a una
    fracción) - por defecto 2, porque en planta siempre entran 2 lotes de
    bines a la vez sobre el silo al arrancar una corrida desde cero, sin
    importar si con uno solo ya alcanzaría el mínimo: la prioridad es
    procesar más materia prima, no la mínima posible para llegar al
    Brix/Ratio (criterio de planta: quedarse corto con un
    bin parcial cuando podría meter más es ineficiente para la producción).
    Pero a media corrida (ver sugerir_siguiente_bin), el caller puede pasar
    max_bines=1 si solo se le acabó UN bin de los dos que tenía corriendo -
    no hace falta reponer los dos si el otro sigue con saldo."""
    pasos_bines = []
    for l in bines:
        if len(pasos_bines) >= max_bines:
            break
        kg_disponible = float(l["kg_saldo"])
        brix_lote = float(l["brix_recepcion"])
        acidez_lote = float(l["acidez"])
        kg_acum += kg_disponible
        brix_pond += brix_lote * kg_disponible
        acidez_pond += acidez_lote * kg_disponible
        pasos_bines.append(_paso_mezcla(l, kg_disponible, False, kg_acum, brix_pond, acidez_pond))
    cumplido = (
        kg_acum > 0
        and (brix_pond / kg_acum) >= brix_min
        and acidez_pond > 0
        and (brix_pond / acidez_pond) >= ratio_min
        and (acidez_pond / kg_acum) <= acidez_max
    )
    return pasos_bines, cumplido


def _ajustar_con_bines_calidad(bines, kg_acum, brix_pond, acidez_pond, brix_min, ratio_min, acidez_max, max_bines=MAX_BINES_AJUSTE):
    """Igual que _ajustar_con_bines (hasta max_bines lotes COMPLETOS, nunca a
    fracción) pero en vez de ir por orden de llegada, en cada uno de los
    cupos elige - de lo que queda disponible - el bin que deja la MEJOR
    mezcla resultante, probando de verdad cada candidato contra lo que ya se
    lleva acumulado (no solo comparando el brix/ratio propio de cada lote
    suelto). Es la alternativa a "el que sigue por
    fecha" - acá la prioridad es ayudar a mantener o subir el Brix Y el
    Ratio sin pasarse de la Acidez máxima, no solo mirar uno de los tres a
    costa de los otros - por eso se compara qué tan por encima de CADA
    mínimo (brix/brix_min y ratio/ratio_min) y por debajo del máximo
    (acidez_max/acidez_test) queda, y se elige el candidato cuyo peor de
    los tres sea el más alto (maximin) - así no gana un bin que dispara el
    ratio pero hunde el brix o dispara la acidez, ni al revés."""
    disponibles = list(bines)
    pasos_bines = []
    while disponibles and len(pasos_bines) < max_bines:
        mejor = mejor_score = None
        for l in disponibles:
            kg_l = float(l["kg_saldo"])
            brix_l = float(l["brix_recepcion"])
            acidez_l = float(l["acidez"])
            kg_test = kg_acum + kg_l
            brix_pond_test = brix_pond + brix_l * kg_l
            acidez_pond_test = acidez_pond + acidez_l * kg_l
            brix_test = brix_pond_test / kg_test
            acidez_test = acidez_pond_test / kg_test
            ratio_test = brix_test / acidez_test if acidez_test > 0 else 0
            score = (min(brix_test / brix_min, ratio_test / ratio_min, acidez_max / acidez_test if acidez_test > 0 else 0), brix_test, ratio_test)
            if mejor is None or score > mejor_score:
                mejor, mejor_score = l, score
        kg_disponible = float(mejor["kg_saldo"])
        brix_lote = float(mejor["brix_recepcion"])
        acidez_lote = float(mejor["acidez"])
        kg_acum += kg_disponible
        brix_pond += brix_lote * kg_disponible
        acidez_pond += acidez_lote * kg_disponible
        pasos_bines.append(_paso_mezcla(mejor, kg_disponible, False, kg_acum, brix_pond, acidez_pond))
        disponibles.remove(mejor)
    cumplido = (
        kg_acum > 0
        and (brix_pond / kg_acum) >= brix_min
        and acidez_pond > 0
        and (brix_pond / acidez_pond) >= ratio_min
        and (acidez_pond / kg_acum) <= acidez_max
    )
    return pasos_bines, cumplido


def _paso_ya_alimentado(r, kg_usado, kg_acum, brix_pond, acidez_pond, estimado=False, saldo_completo=False):
    brix_mezcla = brix_pond / kg_acum
    acidez_mezcla = acidez_pond / kg_acum
    ratio_mezcla = brix_mezcla / acidez_mezcla if acidez_mezcla > 0 else None
    return {
        "numero": r["lote_numero"],
        "proveedor": r["proveedor"],
        "fecha_ingreso": r["fecha_ingreso"],
        "tipo_almacen": r["tipo_almacen_origen"],
        "brix_lote": float(r["brix_recepcion"]),
        "acidez_lote": float(r["acidez"]),
        "ratio_lote": float(r["ratio"]) if r["ratio"] is not None else None,
        "kg_usado": round(kg_usado, 2),
        "kg_acumulado": round(kg_acum, 2),
        "brix_mezcla": round(brix_mezcla, 2),
        "acidez_mezcla": round(acidez_mezcla, 3),
        "ratio_mezcla": round(ratio_mezcla, 2) if ratio_mezcla is not None else None,
        "estimado": estimado,
        "saldo_completo": saldo_completo,
    }


@app.get("/api/corridas/{corrida_id}/sugerir-siguiente-bin")
def sugerir_siguiente_bin(corrida_id: int, brix_min: float, ratio_min: float, acidez_max: float, modo: str = "fecha", n_bines: int = 1):
    """Para cuando una corrida está a mitad de proceso y se acaba un lote de
    bines: a diferencia del sugeridor general (que arranca de cero asumiendo
    que se usará el lote de Silo completo), este parte de lo que está
    entrando EN ESTE MOMENTO al tanque que se está llenando. La señal de si un
    lote sigue ahí no es si su kg está confirmado en 'Registrar consumo'
    (a veces se confirma un "avance" del kg mientras el lote sigue
    metiéndose) sino si todavía le queda SALDO: sin saldo, ya no puede
    seguir aportando, así que se cuenta como historia (se devuelve aparte,
    sin sumar al cálculo); con saldo, sigue siendo parte del tanque activo
    - se usa el kg confirmado tal cual si ya lo hay, o el saldo como
    estimado si sigue pendiente. Sugiere el/los siguiente(s) bin(es) que
    hacen falta para llegar al Brix y Ratio mínimos sin pasarse de la
    Acidez máxima.

    n_bines: cuántos bines se te acabaron de verdad (1 o 2) - eso es lo que
    se repone, no siempre 2 (si solo se te acabó uno de los dos que tenías
    corriendo, el otro sigue con saldo y no hace falta tocarlo).

    modo="fecha" (por defecto): el siguiente en la cola por orden de
    llegada - fácil de calcular a mano con solo mirar la fecha, se usa para
    no dejar ningún lote esperando demasiado.
    modo="calidad": en vez de por fecha, elige el/los bin(es) que más
    ayudan a mantener o subir el Brix/Ratio de la mezcla resultante - esto
    sí hace falta calcularlo, no es solo mirar una fecha."""
    if n_bines not in (1, 2):
        raise HTTPException(status_code=400, detail="El número de bines debe ser 1 o 2.")
    with engine.connect() as conn:
        corrida = one(conn.execute(text("SELECT id, nombre FROM corridas WHERE id = :id"), {"id": corrida_id}))
        if corrida is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")

        registrado = rows(conn.execute(
            text(
                """
                SELECT a.lote_numero, a.kg_asignados, a.tipo_almacen_origen, a.creado_en,
                       l.proveedor, l.fecha_ingreso, l.brix_recepcion, l.acidez, l.ratio,
                       l.peso_neto_kg, v.kg_saldo,
                       (a.creado_en = (
                           SELECT MAX(a2.creado_en) FROM asignaciones a2
                           WHERE a2.lote_numero = a.lote_numero
                       )) AS es_ultima_asignacion
                FROM asignaciones a
                JOIN lotes l ON l.numero = a.lote_numero
                JOIN v_saldo_lotes v ON v.numero = a.lote_numero
                WHERE a.corrida_id = :c
                ORDER BY a.creado_en ASC
                """
            ),
            {"c": corrida_id},
        ))

        bines = rows(conn.execute(text(
            """
            SELECT numero, proveedor, fecha_ingreso, tipo_almacen, kg_saldo, brix_recepcion, acidez, ratio
            FROM v_saldo_lotes
            WHERE kg_saldo > 0 AND brix_recepcion IS NOT NULL AND acidez IS NOT NULL AND acidez > 0
                  AND tipo_almacen = 'BINES' AND UPPER(TRIM(estado_actual)) = 'EN ESPERA'
            ORDER BY fecha_ingreso ASC, numero ASC
            """
        )))

    if not registrado:
        return {
            "corrida_nombre": corrida["nombre"],
            "tiene_registros": False,
            "lotes_sin_calidad": [],
        }

    # La señal de si un lote sigue en el tanque activo NO es si su kg está
    # confirmado o no en Registrar consumo (a veces se
    # confirma un "avance" del kg mientras el lote sigue metiéndose todavía,
    # sin que eso signifique que ya terminó) - la señal real es si al lote
    # le queda saldo Y esta es su asignación más reciente. Lo segundo hace
    # falta porque el mismo saldo restante puede ya estar pendiente en OTRA
    # corrida más nueva (caso real: un lote con saldo
    # en la corrida 19 porque ese saldo ya estaba metiéndose en la corrida
    # 20) - sin este chequeo, ese saldo se contaría dos veces, una vez en
    # cada corrida. Si no le queda saldo, o si le queda pero ya hay una
    # asignación más nueva de ese mismo lote en otro lado, ya es historia:
    # no importa que su kg esté confirmado o no acá, no puede seguir
    # aportando A ESTA corrida. Si le queda saldo y esta es la asignación
    # más reciente, sigue siendo parte del tanque activo - se usa el kg
    # confirmado tal cual si ya lo hay (dato real, no hace falta
    # estimarlo), o el saldo como estimado si sigue "pendiente".
    kg_acum = brix_pond = acidez_pond = 0.0
    actual = []
    historial = []
    lotes_sin_calidad = []
    for r in registrado:
        if r["brix_recepcion"] is None or r["acidez"] is None or float(r["acidez"]) <= 0:
            lotes_sin_calidad.append(r["lote_numero"])
            continue
        saldo = float(r["kg_saldo"]) if r["kg_saldo"] is not None else 0.0
        sigue_activo = saldo > 0 and bool(r["es_ultima_asignacion"])
        if not sigue_activo:
            kg = float(r["kg_asignados"]) if r["kg_asignados"] is not None else 0.0
            if kg <= 0:
                continue
            historial.append({
                "numero": r["lote_numero"],
                "proveedor": r["proveedor"],
                "fecha_ingreso": r["fecha_ingreso"],
                "tipo_almacen": r["tipo_almacen_origen"],
                "brix_lote": float(r["brix_recepcion"]),
                "acidez_lote": float(r["acidez"]),
                "ratio_lote": float(r["ratio"]) if r["ratio"] is not None else None,
                "kg_usado": round(kg, 2),
            })
            continue
        if r["kg_asignados"] is not None:
            kg = float(r["kg_asignados"])
            estimado = False
            saldo_completo = False
        else:
            kg = saldo
            estimado = True
            # si el saldo es igual al peso neto del lote, todavía no se le
            # ha tocado nada (ni acá ni en ninguna otra corrida) - "saldo"
            # confunde ahí, porque no es un resto, es el lote completo.
            peso_neto = float(r["peso_neto_kg"]) if r["peso_neto_kg"] is not None else None
            saldo_completo = peso_neto is not None and abs(saldo - peso_neto) < 0.01
        if kg <= 0:
            continue
        kg_acum += kg
        brix_pond += float(r["brix_recepcion"]) * kg
        acidez_pond += float(r["acidez"]) * kg
        actual.append(_paso_ya_alimentado(r, kg, kg_acum, brix_pond, acidez_pond, estimado=estimado, saldo_completo=saldo_completo))

    if kg_acum == 0:
        # o no hay ningún lote "pendiente" ahora mismo (todo lo registrado ya
        # tiene kg confirmado - la corrida está entre un tanque y el
        # siguiente), o los que hay no tienen saldo/calidad para estimar.
        return {
            "corrida_nombre": corrida["nombre"],
            "tiene_registros": True,
            "sin_kg_confirmado": True,
            "historial": historial,
            "lotes_sin_calidad": lotes_sin_calidad,
        }

    ya_cumple = (
        (brix_pond / kg_acum) >= brix_min
        and acidez_pond > 0
        and (brix_pond / acidez_pond) >= ratio_min
        and (acidez_pond / kg_acum) <= acidez_max
    )

    if modo == "calidad":
        pasos_bines, cumplido = _ajustar_con_bines_calidad(bines, kg_acum, brix_pond, acidez_pond, brix_min, ratio_min, acidez_max, max_bines=n_bines)
    else:
        pasos_bines, cumplido = _ajustar_con_bines(bines, kg_acum, brix_pond, acidez_pond, brix_min, ratio_min, acidez_max, max_bines=n_bines)

    return {
        "corrida_nombre": corrida["nombre"],
        "modo": modo,
        "tiene_registros": True,
        "actual": actual,
        "historial": historial,
        "lotes_sin_calidad": lotes_sin_calidad,
        "brix_actual": round(brix_pond / kg_acum, 2),
        "ratio_actual": round(brix_pond / acidez_pond, 2) if acidez_pond > 0 else None,
        "acidez_actual": round(acidez_pond / kg_acum, 3),
        "cumplido_ya": ya_cumple,
        "pasos_bines": pasos_bines,
        "cumplido": cumplido,
    }


@app.get("/api/lotes/{numero}")
def obtener_lote(numero: int):
    with engine.connect() as conn:
        result = conn.execute(text("SELECT * FROM v_saldo_lotes WHERE numero = :n"), {"n": numero})
        lote = one(result)
        if lote is None:
            raise HTTPException(status_code=404, detail=f"El lote {numero} no está en el maestro. Sincronícelo primero.")
        return lote


@app.get("/api/lotes/{numero}/trazabilidad")
def trazabilidad_lote(numero: int):
    """Trazabilidad "hacia adelante" de un lote: a qué corridas alimentó y
    qué productos de salida dio cada una de esas corridas - la pregunta
    "este lote, ¿en qué terminó?" (útil ante un reclamo de un proveedor,
    o para un auditor). No reparte el PT entre lotes a prorrata (no hay
    forma honesta de saber cuánto de un tambor vino de cada lote una vez
    mezclados en tanque) - se muestra, por cada corrida que usó este lote,
    la lista completa de lo que esa corrida produjo, igual que ya se
    reporta en el PDF/Excel de esa corrida."""
    with engine.connect() as conn:
        lote = one(conn.execute(text("SELECT * FROM v_saldo_lotes WHERE numero = :n"), {"n": numero}))
        if lote is None:
            raise HTTPException(status_code=404, detail=f"El lote {numero} no está en el maestro. Sincronícelo primero.")

        corridas = rows(conn.execute(
            text(
                """
                SELECT a.id AS asignacion_id, c.id AS corrida_id, c.nombre AS corrida_nombre,
                       c.tipo_proceso, c.fecha_inicio, c.fecha_final, c.estado,
                       a.kg_asignados, a.bines_consumidos, a.turno, a.creado_en
                FROM asignaciones a
                JOIN corridas c ON c.id = a.corrida_id
                WHERE a.lote_numero = :n
                ORDER BY c.fecha_inicio
                """
            ),
            {"n": numero},
        ))

        for c in corridas:
            c["productos"] = rows(conn.execute(
                text(
                    """
                    SELECT id, producto, tipo, tambores, peso_neto_tambor_kg,
                           pt_kg, volumen_litros, cuenta_como_pt
                    FROM corrida_productos
                    WHERE corrida_id = :cid
                    ORDER BY producto
                    """
                ),
                {"cid": c["corrida_id"]},
            ))

        return {"lote": lote, "corridas": corridas}


ESTADOS_VALIDOS = {"PROCESADO", "EN PROCESO", "EN ESPERA"}

# un lote puede estar repartido entre varios sitios a la vez (dos lotes
# combinados en un mismo silo, o un lote entre silo 1 y silo 2) - por eso
# la ubicación se guarda como una combinación de estos, unida con " / ",
# en vez de limitarla a una sola opción de una lista fija.
UBICACIONES_BASE = ["Tolva", "Silo 1", "Silo 2", "Bines"]


def ubicacion_es_valida(valor: str) -> bool:
    partes = [p.strip() for p in valor.split("/")]
    return bool(partes) and len(set(partes)) == len(partes) and all(p in UBICACIONES_BASE for p in partes)


class ActualizarEstadoLote(BaseModel):
    estado: Optional[str] = None  # None = volver a usar el que trae el Sheet


@app.post("/api/lotes/{numero}/estado")
def actualizar_estado_lote(numero: int, body: ActualizarEstadoLote):
    """Override manual de producción sobre el estado del lote, para cuando
    Calidad todavía no actualizó el Sheet. Mandar estado=null vuelve a usar
    el valor del Sheet."""
    valor = body.estado.strip().upper() if body.estado else None
    if valor and valor not in ESTADOS_VALIDOS:
        raise HTTPException(status_code=400, detail=f"Estado inválido. Utilice uno de: {', '.join(ESTADOS_VALIDOS)}.")
    with engine.begin() as conn:
        result = conn.execute(
            text("UPDATE lotes SET estado_manual = :v WHERE numero = :n RETURNING numero"),
            {"v": valor, "n": numero},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail=f"El lote {numero} no está en el maestro.")
    return {"ok": True}


class ActualizarUbicacionLote(BaseModel):
    ubicacion: Optional[str] = None  # None = volver a usar la que trae el Sheet


@app.post("/api/lotes/{numero}/ubicacion")
def actualizar_ubicacion_lote(numero: int, body: ActualizarUbicacionLote):
    """Override manual de producción sobre la ubicación del lote."""
    valor = body.ubicacion.strip() if body.ubicacion else None
    if valor and not ubicacion_es_valida(valor):
        raise HTTPException(status_code=400, detail=f"Ubicación inválida. Utilice una combinación de: {', '.join(UBICACIONES_BASE)}.")
    with engine.begin() as conn:
        result = conn.execute(
            text("UPDATE lotes SET ubicacion_manual = :v WHERE numero = :n RETURNING numero"),
            {"v": valor, "n": numero},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail=f"El lote {numero} no está en el maestro.")
    return {"ok": True}


class ActualizarPesoLote(BaseModel):
    peso_neto_kg: Optional[float] = None  # None = destrabar y volver a usar el peso que trae el Sheet


@app.post("/api/lotes/{numero}/peso")
def actualizar_peso_lote(numero: int, body: ActualizarPesoLote):
    """Corrige a mano el peso neto de un lote (ej. el Sheet trae un peso
    viejo/equivocado) y lo congela contra el sincronizador automático -
    mandar peso_neto_kg=null lo destraba y vuelve a dejar que el Sheet
    mande ese valor en la próxima sincronización."""
    if body.peso_neto_kg is not None and body.peso_neto_kg <= 0:
        raise HTTPException(status_code=400, detail="El peso debe ser mayor a 0.")
    with engine.begin() as conn:
        if body.peso_neto_kg is None:
            result = conn.execute(
                text("UPDATE lotes SET peso_congelado = false WHERE numero = :n RETURNING numero"),
                {"n": numero},
            )
        else:
            result = conn.execute(
                text(
                    "UPDATE lotes SET peso_neto_kg = :peso, peso_congelado = true "
                    "WHERE numero = :n RETURNING numero"
                ),
                {"peso": body.peso_neto_kg, "n": numero},
            )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail=f"El lote {numero} no está en el maestro.")
    return {"ok": True}


class NuevoLoteReproceso(BaseModel):
    numero: int
    descripcion: Optional[str] = None
    kg: float
    brix: Optional[float] = None
    acidez: Optional[float] = None
    fecha_ingreso: Optional[str] = None   # AAAA-MM-DD; si no viene, hoy


def _insertar_lote_reproceso(conn, numero: int, proveedor: str, fecha, kg: float, brix, acidez) -> int:
    """Crea el lote derivado de reproceso (número en negativo, sin lote de origen). Devuelve su número."""
    derivado = -numero
    if conn.execute(text("SELECT 1 FROM lotes WHERE numero IN (:n, :d)"), {"n": numero, "d": derivado}).scalar():
        raise HTTPException(
            status_code=409,
            detail=f"El número {numero} ya lo usa otro lote. Elija uno que no esté en la lista de lotes, por ejemplo el código que traía el lote observado.",
        )
    ratio = round(brix / acidez, 2) if brix and acidez else None
    conn.execute(
        text(
            """
            INSERT INTO lotes (numero, proveedor, procedencia, fecha_ingreso, tipo_almacen, peso_neto_kg,
                               brix_recepcion, acidez, ratio, estado_manual, peso_congelado, lote_origen_numero)
            VALUES (:d, :prov, NULL, :f, 'SILO', :kg, :b, :a, :r, 'EN ESPERA', true, NULL)
            """
        ),
        {"d": derivado, "prov": proveedor, "f": fecha, "kg": kg, "b": brix, "a": acidez, "r": ratio},
    )
    return derivado


@app.post("/api/lotes/reproceso")
def crear_lote_reproceso(body: NuevoLoteReproceso):
    """Agrega un lote de REPROCESO: jugo que se vuelve a procesar (p. ej. cilindros observados de otra campaña). No se fabrica
    como una corrida nueva: entra como un lote más y se consume desde «Registrar consumo». Se guarda como lote derivado
    (número en negativo, sin lote de origen), así que no cuenta como stock ni como MP entregada, igual que los PRE CC; se
    reconoce porque su proveedor empieza por «REPROCESO»."""
    if body.numero <= 0:
        raise HTTPException(status_code=400, detail="Escriba el número del lote de reproceso (un número mayor a 0).")
    if not (0 < body.kg <= 1_000_000):
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor a 0 kg.")
    if body.brix is not None and not (0 <= body.brix <= 100):
        raise HTTPException(status_code=400, detail="El Brix debe estar entre 0 y 100.")
    if body.acidez is not None and not (0 <= body.acidez <= 50):
        raise HTTPException(status_code=400, detail="La acidez debe estar entre 0 y 50.")
    descripcion = (body.descripcion or "").strip()
    if len(descripcion) > 80:
        raise HTTPException(status_code=400, detail="La descripción es demasiado larga (máximo 80 caracteres).")
    try:
        fecha = datetime.strptime(body.fecha_ingreso, "%Y-%m-%d").date() if body.fecha_ingreso else datetime.now(timezone(timedelta(hours=-5))).date()
    except ValueError:
        raise HTTPException(status_code=400, detail="La fecha no es válida. Utilice el formato AAAA-MM-DD.")
    proveedor = f"REPROCESO ({descripcion.upper()})" if descripcion else "REPROCESO"
    try:
        with engine.begin() as conn:
            derivado = _insertar_lote_reproceso(conn, body.numero, proveedor, fecha, body.kg, body.brix, body.acidez)
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)
    return {"ok": True, "numero": derivado}


SYNC_INTERVAL_SEGUNDOS = 20 * 60  # cada 20 minutos

# Estado en memoria del último sync (manual o automático) - se reinicia con
# cada despliegue, pero eso solo significa que el mensaje "última sincronización"
# queda en blanco hasta el próximo sync (a lo sumo 20 min) - no se pierde nada
# de la tabla lotes, que sigue intacta.
_estado_sync = {"ultima": None, "resultado": None, "error": None}


def _correr_sync(marcar_error_como_502=False):
    try:
        resultado = sincronizar_lotes(engine)
        _estado_sync["ultima"] = datetime.now(timezone.utc).isoformat()
        _estado_sync["resultado"] = resultado
        _estado_sync["error"] = None
        return resultado
    except Exception as e:
        _estado_sync["ultima"] = datetime.now(timezone.utc).isoformat()
        _log.error("Falló la sincronización de lotes: %s", e)
        _estado_sync["error"] = "No se pudo conectar con la hoja de recepción."
        if marcar_error_como_502:
            raise HTTPException(status_code=502, detail="No se pudo sincronizar con la hoja de recepción. Intente nuevamente; si el problema continúa, avise al administrador.")
        raise


async def _sync_periodico():
    """Corre sincronizar_lotes() solo, cada SYNC_INTERVAL_SEGUNDOS - primero
    apenas arranca el servicio (o después de cada deploy), y de ahí en
    adelante en bucle. Usa to_thread porque sincronizar_lotes() es una
    función normal (bloqueante: descarga el CSV y hace queries síncronas) -
    sin esto, trabarla en el loop de asyncio congelaría el resto de la app
    mientras dura la descarga."""
    while True:
        try:
            await asyncio.to_thread(_correr_sync)
        except Exception as e:
            print(f"[sync automático] error: {e}")
        await asyncio.sleep(SYNC_INTERVAL_SEGUNDOS)


@app.on_event("startup")
async def iniciar_sync_periodico():
    asyncio.create_task(_sync_periodico())


async def _sync_recepcion_my_periodico():
    """Hoja de recepción de maracuyá (Google Sheets): se copia sola cada 20 minutos si hay una hoja conectada. Un fallo no detiene nada."""
    import maracuya_recepcion
    await asyncio.sleep(90)
    while True:
        try:
            await asyncio.to_thread(maracuya_recepcion.sincronizar_si_hay, engine)
        except Exception as e:
            print(f"[sync recepción maracuyá] error: {e}")
        await asyncio.sleep(SYNC_INTERVAL_SEGUNDOS)


@app.on_event("startup")
async def iniciar_sync_recepcion_my():
    asyncio.create_task(_sync_recepcion_my_periodico())


async def _copia_diaria_periodica():
    """Copia de los datos una vez al día (ver copia_diaria.py). Se revisa cada hora; si falla, se reintenta a los 10 minutos."""
    await asyncio.sleep(30)
    while True:
        espera = 3600
        try:
            await asyncio.to_thread(copia_diaria.hacer_copia, engine)
        except Exception as e:
            print(f"[copia diaria] error: {e}")
            espera = 600
        await asyncio.sleep(espera)


@app.on_event("startup")
async def iniciar_copia_diaria():
    asyncio.create_task(_copia_diaria_periodica())


@app.get("/api/sync/estado")
def sync_estado():
    """Para que la página muestre 'última sincronización: hace X min' y
    confirme que el sync automático de verdad está corriendo, no solo que
    se supone que corre."""
    return _estado_sync


@app.post("/api/sync/lotes")
def sync_lotes_endpoint():
    """Trae los lotes nuevos/actualizados desde el Google Sheet de
    recepción ahora mismo, sin esperar al próximo sync automático - lo mismo
    que hace `python sync_lotes.py`, pero desde un botón en la página."""
    return _correr_sync(marcar_error_como_502=True)


# ---------------------------------------------------------------------------
# corridas
# ---------------------------------------------------------------------------
_orden_corridas_listo = False


def _asegurar_orden_corridas() -> bool:
    """El orden que el usuario le da a la lista de «Corridas» se guarda en su propia tabla, que se crea sola la
    primera vez que se usa (así no hace falta correr ningún script en cada PC). Devuelve False si no se pudo crear."""
    global _orden_corridas_listo
    if _orden_corridas_listo:
        return True
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS corridas_orden ("
                "corrida_id INTEGER PRIMARY KEY REFERENCES corridas(id) ON DELETE CASCADE, posicion INTEGER NOT NULL)"
            ))
    except Exception as e:
        print(f"[orden de corridas] no se pudo crear la tabla: {e}")
        return False
    _orden_corridas_listo = True
    return True


# kg de REPROCESO (jugo que se vuelve a procesar, p. ej. cilindros observados) por corrida: no son MP nueva y no están en
# `kg_asignados_total` (así los totales del período no cuentan dos veces la misma fruta), pero la tarjeta de la corrida los
# muestra aparte para que el total coincida con el de la hoja de planta
_SQL_KG_REPROCESO = (
    "LEFT JOIN (SELECT a.corrida_id, SUM(a.kg_asignados) AS kg FROM asignaciones a JOIN lotes l ON l.numero = a.lote_numero "
    "WHERE l.numero < 0 AND upper(btrim(l.proveedor)) LIKE 'REPROCESO%' GROUP BY a.corrida_id) rp ON rp.corrida_id = v.id"
)


@app.get("/api/corridas")
def listar_corridas(abiertas: bool = False, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
    cd, ch = _ventana_campana(camp_desde, camp_hasta)
    # las corridas todavía abiertas se ven siempre; las demás, solo si son de la campaña elegida
    donde = f" WHERE (v.fecha_final IS NULL OR ({_sql_campana('v.fecha_inicio')})) " if (cd or ch) else ""
    par = {"cd": cd, "ch": ch}
    # la lista sale siempre por fecha de inicio; `posicion` es el lugar que el usuario le dio a mano (NULL = sin elegir)
    con_orden = not abiertas and _asegurar_orden_corridas()
    with engine.connect() as conn:
        if abiertas:
            result = conn.execute(
                text(
                    "SELECT id, nombre, fecha_inicio, fecha_final, mp_kg_objetivo, tipo_proceso "
                    "FROM corridas WHERE estado = 'abierta' ORDER BY fecha_inicio DESC"
                )
            )
        elif con_orden:
            result = conn.execute(
                text(
                    "SELECT v.*, o.posicion, COALESCE(rp.kg, 0) AS kg_reproceso FROM v_cuadre_corridas v "
                    "LEFT JOIN corridas_orden o ON o.corrida_id = v.id " + _SQL_KG_REPROCESO + donde + " ORDER BY v.fecha_inicio DESC, v.id DESC"
                ), par
            )
        else:
            result = conn.execute(
                text("SELECT v.*, COALESCE(rp.kg, 0) AS kg_reproceso FROM v_cuadre_corridas v " + _SQL_KG_REPROCESO + donde + " ORDER BY v.fecha_inicio DESC, v.id DESC"), par
            )
        return rows(result)


@app.get("/api/corridas/completitud")
def completitud_corridas():
    """Qué datos tiene cargados cada corrida, para el semáforo de la lista de «Corridas»: lotes (con kg y con brix de línea),
    producto terminado, mediciones de tanque y paradas. Una sola consulta para todas las corridas."""
    with engine.connect() as conn:
        return rows(conn.execute(text(
            """
            SELECT c.id,
                   COALESCE(a.n, 0)        AS lotes,
                   COALESCE(a.sin_kg, 0)   AS sin_kg,
                   COALESCE(a.sin_brix, 0) AS sin_brix,
                   COALESCE(p.pt, 0)       AS pt_kg,
                   COALESCE(t.n, 0)        AS tanques,
                   COALESCE(t.litros, 0)   AS litros,
                   COALESCE(pa.n, 0)       AS paradas,
                   COALESCE(pa.minutos, 0) AS minutos_parada
            FROM corridas c
            LEFT JOIN (SELECT corrida_id, count(*) AS n,
                              count(*) FILTER (WHERE kg_asignados IS NULL)       AS sin_kg,
                              count(*) FILTER (WHERE brix_produccion IS NULL)    AS sin_brix
                       FROM asignaciones GROUP BY corrida_id) a ON a.corrida_id = c.id
            LEFT JOIN (SELECT corrida_id, SUM(pt_kg) AS pt FROM corrida_productos
                       WHERE tipo = 'salida' AND cuenta_como_pt GROUP BY corrida_id) p ON p.corrida_id = c.id
            LEFT JOIN (SELECT corrida_id, count(*) AS n, SUM(litros) AS litros FROM mediciones_tanque GROUP BY corrida_id) t ON t.corrida_id = c.id
            LEFT JOIN (SELECT corrida_id, count(*) AS n,
                              ROUND(SUM(EXTRACT(EPOCH FROM (hora_fin - hora_inicio)) / 60)) AS minutos
                       FROM paradas GROUP BY corrida_id) pa ON pa.corrida_id = c.id
            """
        )))


class OrdenCorridas(BaseModel):
    ids: List[int]      # todas las corridas de la lista, de arriba hacia abajo


# va antes de "/api/corridas/{corrida_id}" para que "orden" no se tome como el id de una corrida
@app.post("/api/corridas/orden")
def guardar_orden_corridas(o: OrdenCorridas):
    """Guarda el orden que el usuario eligió en la lista de «Corridas» (se comparte entre todos los equipos)."""
    ids = list(dict.fromkeys(o.ids))
    if not _asegurar_orden_corridas():
        raise HTTPException(status_code=500, detail="No se pudo guardar el orden de las corridas.")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM corridas_orden"))
        if ids:
            conn.execute(
                text(
                    "INSERT INTO corridas_orden (corrida_id, posicion) "
                    "SELECT t.i, t.p FROM unnest(CAST(:ids AS integer[]), CAST(:ps AS integer[])) AS t(i, p) "
                    "WHERE EXISTS (SELECT 1 FROM corridas c WHERE c.id = t.i)"
                ),
                {"ids": ids, "ps": list(range(1, len(ids) + 1))},
            )
    return {"ok": True}


def _sql_stock_total_asof(fecha_param: str) -> str:
    """Stock total de planta (todos los lotes, no solo los de una corrida)
    "as of" una fecha - mismo criterio de corte que _SQL_KG_SALDO_AL_CIERRE
    (solo cuenta asignaciones con creado_en <= fecha+5h, Perú->UTC), pero
    aplicado a TODOS los lotes en vez de a los de una sola corrida.

    Corrige un error real: antes, stock_inicio_kg/stock_cierre_kg se
    calculaban con el stock EN VIVO al momento de ejecutar el INSERT/UPDATE
    - si alguien crea o finaliza una corrida con una fecha_inicio/fecha_final
    atrasada (ej. "en realidad empezó/terminó hace unas horas"), el número
    quedaba contaminado con consumo registrado DESPUÉS de esa fecha (incluido
    el de una corrida nueva que ya estaba corriendo). Se detectó que
    el stock de cierre de una corrida ya cerrada coincidía exacto con el
    stock EN VIVO de ese momento, en vez de quedarse fijo en su propia fecha
    de cierre real.

    Un lote cuenta si su saldo reconstruido "as of" la fecha es > 0, Y
    ADEMÁS (ese saldo reconstruido es distinto del saldo EN VIVO de hoy -
    o sea que sí hubo consumo real registrado entre la fecha y ahora que
    explica la diferencia, así que el número reconstruido es confiable) O
    (su estado actual sigue siendo EN PROCESO/EN ESPERA). Sin esto, un lote
    que ya está "Procesado" HOY (por consumo real de una corrida posterior)
    quedaba excluido incluso de una fecha de corte anterior a ese consumo -
    exactamente el error ya observado. La segunda condición (estado
    actual) sigue haciendo falta para no reintroducir el "ruido" ya conocido
    de lotes que Trazabilidad marca Procesado sin que la app tenga registrado
    su consumo real (caso del lote #2396) - esos nunca cambian entre
    la fecha de corte y ahora, así que la primera condición los excluye.

    También filtra l.fecha_ingreso <= la fecha de corte - un lote que
    todavía no había llegado a planta en esa fecha no puede contar como
    stock disponible en ese momento. Sin esto, cualquier lote sincronizado
    DESPUÉS de la fecha de corte se contaba igual con su peso completo
    (nunca tuvo asignaciones antes del corte, así que su "saldo
    reconstruido" salía = peso_neto completo) - inflaba muchísimo el
    número para fechas de corte antiguas (se detectó con corridas de
    varios días atrás, ~400-500 mil kg de más)."""
    return f"""
        (SELECT COALESCE(SUM(t.asof_saldo), 0) FROM (
            SELECT
                l.peso_neto_kg - COALESCE((
                    SELECT SUM(a2.kg_asignados) FROM asignaciones a2
                    WHERE a2.lote_numero = l.numero
                      AND a2.creado_en <= (CAST(:{fecha_param} AS timestamp) + interval '5 hours')
                ), 0) AS asof_saldo,
                l.peso_neto_kg - COALESCE((
                    SELECT SUM(a3.kg_asignados) FROM asignaciones a3
                    WHERE a3.lote_numero = l.numero
                ), 0) AS live_saldo,
                UPPER(TRIM(COALESCE(l.estado_manual, l.estado_fuente))) AS estado_actual
            FROM lotes l
            WHERE l.fecha_ingreso <= CAST(:{fecha_param} AS timestamp)
              AND l.numero >= 0  -- un lote derivado (PreCC) es producto, no MP: no cuenta acá
        ) t
        WHERE t.asof_saldo > 0.01
          AND (t.asof_saldo IS DISTINCT FROM t.live_saldo OR t.estado_actual IN ('EN PROCESO', 'EN ESPERA')))
    """


class NuevaCorrida(BaseModel):
    nombre: str
    tipo_proceso: Optional[str] = None
    fecha_inicio: str  # viene de <input type="datetime-local">, ej "2026-09-03T14:30"


@app.post("/api/corridas")
def crear_corrida(c: NuevaCorrida):
    nombre = c.nombre.strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre de la corrida no puede estar vacío.")
    try:
        with engine.begin() as conn:
            if conn.execute(text("SELECT 1 FROM corridas WHERE nombre = :n"), {"n": nombre}).scalar():
                raise HTTPException(status_code=409, detail=f"Ya existe una corrida con el nombre «{nombre}».")
            result = conn.execute(
                text(
                    f"""
                    INSERT INTO corridas (nombre, tipo_proceso, fecha_inicio, estado, stock_inicio_kg)
                    VALUES (:nombre, :tipo_proceso, :fecha_inicio, 'abierta',
                            {_sql_stock_total_asof('fecha_inicio')})
                    RETURNING id
                    """
                ),
                {"nombre": nombre, "tipo_proceso": c.tipo_proceso, "fecha_inicio": c.fecha_inicio},
            )
            new_id = result.scalar()
        return {"id": new_id, "ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)


class EditarCorrida(BaseModel):
    nombre: str
    tipo_proceso: Optional[str] = None
    fecha_inicio: Optional[str] = None    # «2026-11-19T00:49»; None = no tocar
    fecha_final: Optional[str] = None     # solo corridas ya cerradas; None = no tocar


def _a_minuto(valor):
    return valor.replace(second=0, microsecond=0) if isinstance(valor, datetime) else valor


@app.post("/api/corridas/{corrida_id}")
def editar_corrida(corrida_id: int, c: EditarCorrida):
    """Corrige nombre, tipo de proceso y horas de inicio/fin de una corrida ya creada (ej. se eligió el tipo equivocado,
    o «en realidad empezó/terminó a otra hora»). La hora de fin solo se corrige en corridas cerradas (la de una abierta
    se pone al finalizarla). Si cambia una hora, el stock de inicio/cierre se vuelve a calcular con ese nuevo momento,
    igual que al crear o finalizar la corrida. No toca las asignaciones."""
    nombre = c.nombre.strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre de la corrida no puede estar vacío.")
    avisos = []
    with engine.begin() as conn:
        actual = conn.execute(text("SELECT estado, fecha_inicio, fecha_final FROM corridas WHERE id = :id"), {"id": corrida_id}).fetchone()
        if actual is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        if conn.execute(text("SELECT 1 FROM corridas WHERE nombre = :n AND id <> :id"), {"n": nombre, "id": corrida_id}).scalar():
            raise HTTPException(status_code=409, detail=f"Ya existe otra corrida con el nombre «{nombre}».")
        nuevo_inicio = _instante(c.fecha_inicio, "hora de inicio") if c.fecha_inicio else actual.fecha_inicio
        nuevo_fin = actual.fecha_final
        if c.fecha_final:
            if actual.estado != "cerrada":
                raise HTTPException(status_code=400, detail="La hora de fin de una corrida abierta se pone al finalizarla.")
            nuevo_fin = _instante(c.fecha_final, "hora de fin")
        if nuevo_fin is not None and nuevo_fin < nuevo_inicio:
            raise HTTPException(status_code=400, detail=f"La hora de fin no puede ser anterior al inicio de la corrida ({_hm(nuevo_inicio)}).")
        cambia_inicio = _a_minuto(nuevo_inicio) != _a_minuto(actual.fecha_inicio)
        cambia_fin = nuevo_fin is not None and _a_minuto(nuevo_fin) != _a_minuto(actual.fecha_final)
        conn.execute(
            text("UPDATE corridas SET nombre = :nombre, tipo_proceso = :tipo_proceso WHERE id = :id"),
            {"id": corrida_id, "nombre": nombre, "tipo_proceso": c.tipo_proceso},
        )
        if cambia_inicio:
            conn.execute(
                text(f"UPDATE corridas SET fecha_inicio = :fecha_inicio, stock_inicio_kg = {_sql_stock_total_asof('fecha_inicio')} WHERE id = :id"),
                {"id": corrida_id, "fecha_inicio": nuevo_inicio},
            )
        if cambia_fin:
            conn.execute(text("UPDATE corridas SET fecha_final = :fecha_final WHERE id = :id"), {"id": corrida_id, "fecha_final": nuevo_fin})
            conn.execute(
                text("UPDATE corridas SET stock_cierre_kg = :s WHERE id = :id"),
                {"id": corrida_id, "s": _stock_de_cierre_por_secuencia(conn, corrida_id, nuevo_fin)},
            )
        if cambia_inicio or cambia_fin:
            fuera = conn.execute(
                text("SELECT count(*) FROM paradas WHERE corrida_id = :c AND (hora_inicio < CAST(:ini AS timestamp) "
                     "OR (CAST(:fin AS timestamp) IS NOT NULL AND COALESCE(hora_fin, hora_inicio) > CAST(:fin AS timestamp)))"),
                {"c": corrida_id, "ini": nuevo_inicio, "fin": nuevo_fin},
            ).scalar()
            if fuera:
                avisos.append(f"{fuera} parada{'s' if fuera != 1 else ''} de esta corrida quedan fuera del nuevo horario.")
        # si el tipo de proceso cambia hacia o desde "PRE CC", los lotes
        # derivados de todo lo ya asignado acá tienen que recalcularse -
        # ej. una corrida creada con el tipo equivocado y corregida después
        # (como pasó con "21-Setiembre PreCC", creada como JCC antes de que
        # existiera la opción PRE CC).
        lotes_afectados = rows(conn.execute(
            text("SELECT DISTINCT lote_numero FROM asignaciones WHERE corrida_id = :c"), {"c": corrida_id}
        ))
        for l in lotes_afectados:
            _sync_lote_derivado_pre_cc(conn, l["lote_numero"])
    return {"ok": True, "avisos": avisos}


class FinalizarCorrida(BaseModel):
    fecha_final: str


@app.post("/api/corridas/{corrida_id}/finalizar")
def finalizar_corrida(corrida_id: int, f: FinalizarCorrida):
    """fecha_final la manda el navegador (hora local de la planta) - NO se
    usa now() del servidor: fecha_inicio se guarda como hora local "de
    pared" (viene de un <input datetime-local>, sin zona horaria) y un servidor
    en la nube suele correr en UTC, así que un now() del servidor quedaría ~5
    horas adelantado frente a fecha_inicio - mismo caso ya resuelto en paradas."""
    with engine.begin() as conn:
        inicio = conn.execute(text("SELECT fecha_inicio FROM corridas WHERE id = :id"), {"id": corrida_id}).scalar()
        if inicio is not None and _instante(f.fecha_final, "hora de fin") < inicio:
            raise HTTPException(status_code=400, detail=f"La hora de fin no puede ser anterior al inicio de la corrida ({_hm(inicio)}).")
        result = conn.execute(
            text("UPDATE corridas SET fecha_final = :fecha_final, estado = 'cerrada' WHERE id = :id AND estado = 'abierta' RETURNING id"),
            {"id": corrida_id, "fecha_final": f.fecha_final},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada o ya estaba cerrada.")
        # la foto del stock al cerrar sigue el orden de las corridas (no la fecha en que se registró cada consumo)
        conn.execute(
            text("UPDATE corridas SET stock_cierre_kg = :s WHERE id = :id"),
            {"id": corrida_id, "s": _stock_de_cierre_por_secuencia(conn, corrida_id, f.fecha_final)},
        )
    return {"ok": True}


@app.post("/api/corridas/{corrida_id}/reabrir")
def reabrir_corrida(corrida_id: int):
    """Vuelve a abrir una corrida ya finalizada - para cuando se olvidó
    registrar el consumo de un lote antes de cerrarla (una vez cerrada,
    deja de aparecer en el selector de 'Registrar consumo'). Se puede
    volver a finalizar normal después."""
    with engine.begin() as conn:
        result = conn.execute(
            text(
                """
                UPDATE corridas SET fecha_final = NULL, estado = 'abierta', stock_cierre_kg = NULL
                WHERE id = :id AND estado = 'cerrada'
                RETURNING id
                """
            ),
            {"id": corrida_id},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada o ya estaba abierta.")
    return {"ok": True}


@app.delete("/api/corridas/{corrida_id}")
def eliminar_corrida(corrida_id: int):
    """Solo se puede borrar una corrida sin asignaciones - para corregir una
    creada por error, no para descartar consumo ya registrado."""
    with engine.begin() as conn:
        n_asignaciones = conn.execute(
            text("SELECT count(*) FROM asignaciones WHERE corrida_id = :id"), {"id": corrida_id}
        ).scalar()
        if n_asignaciones > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Esta corrida ya tiene {n_asignaciones} asignación(es) de consumo; no se puede eliminar para no perder ese registro.",
            )
        result = conn.execute(text("DELETE FROM corridas WHERE id = :id RETURNING id"), {"id": corrida_id})
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
    return {"ok": True}


@app.get("/api/corridas/{corrida_id}/asignaciones")
def listar_asignaciones(corrida_id: int):
    with engine.connect() as conn:
        if conn.execute(text("SELECT 1 FROM corridas WHERE id = :c"), {"c": corrida_id}).scalar() is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        result = conn.execute(
            text(
                """
                SELECT a.id, a.lote_numero, l.proveedor, a.turno, a.kg_asignados,
                       a.bines_consumidos, a.tipo_almacen_origen, a.porcentaje_descuento, a.observaciones, a.creado_en,
                       v.peso_neto_kg, v.kg_saldo AS saldo_actual_lote, v.bines_totales, v.bines_saldo
                FROM asignaciones a
                JOIN lotes l ON l.numero = a.lote_numero
                JOIN v_saldo_lotes v ON v.numero = a.lote_numero
                WHERE a.corrida_id = :c
                ORDER BY a.creado_en DESC
                """
            ),
            {"c": corrida_id},
        )
        return rows(result)


@app.get("/api/productos")
def listar_todos_productos():
    """Productos de salida de todas las corridas, con el nombre y el MP kg
    de su corrida ya incluidos - para los dashboards de rendimiento y
    producto terminado (evita pedir corrida por corrida)."""
    with engine.connect() as conn:
        result = conn.execute(
            text(
                """
                SELECT cp.id, cp.corrida_id, c.nombre AS corrida_nombre, c.fecha_inicio,
                       c.tipo_proceso, c.mp_kg_objetivo, cp.producto, cp.tipo, cp.tambores,
                       cp.peso_neto_tambor_kg, cp.pt_kg, cp.volumen_litros, cp.cuenta_como_pt
                FROM corrida_productos cp
                JOIN corridas c ON c.id = cp.corrida_id
                ORDER BY c.fecha_inicio DESC
                """
            )
        )
        return rows(result)


@app.get("/api/corridas/{corrida_id}/productos")
def listar_productos_corrida(corrida_id: int):
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT id, producto, tipo, tambores, peso_neto_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt, observaciones "
                "FROM corrida_productos WHERE corrida_id = :c ORDER BY producto"
            ),
            {"c": corrida_id},
        )
        return rows(result)


# El saldo de un lote (v_saldo_lotes.kg_saldo / bines_saldo) es UN SOLO número
# global - si una corrida POSTERIOR sigue consumiendo un lote que esta corrida
# también usó, ese saldo baja para todos, incluido el reporte de una corrida
# ya cerrada (caso real con el lote 2393/2402: el reporte del 9 de
# setiembre mostraba 0 de saldo porque la corrida del 10 ya se lo había
# terminado, cuando lo que quería ver era la foto de CUANDO CERRÓ esa corrida).
# Para una corrida ya cerrada (fecha_final IS NOT NULL), estas expresiones
# recalculan el saldo usando solo las asignaciones creadas hasta esa fecha de
# cierre (+5h para pasar de hora Perú a UTC, igual criterio que ahora_peru) -
# una foto fija que ya no se mueve aunque después otra corrida use el resto.
# Para una corrida todavía abierta (fecha_final NULL) se usa el saldo en vivo,
# igual que siempre - ahí sí interesa ver el número más fresco.
#
# IMPORTANTE: el corte por fecha (creado_en <= cierre) SOLO debe aplicarse a
# asignaciones de OTRAS corridas - las de la corrida :c misma cuentan SIEMPRE,
# sin importar cuándo se registraron. Sin esto, un lote que esta corrida
# consumió pero cuya asignación se guardó/editó DESPUÉS de darle "Finalizar"
# (flujo normal: cerrar y después terminar de cargar el detalle) se excluía a
# sí mismo del cálculo, y el reporte mostraba el lote como si nunca lo hubiera
# tocado (caso real con los lotes 2449/2450 de la corrida 94 - salía
# el saldo completo del lote en vez del que de verdad quedaba).
_SQL_KG_SALDO_AL_CIERRE = """
    CASE WHEN CAST(:fecha_final AS timestamp) IS NULL THEN v.kg_saldo ELSE
        l.peso_neto_kg - COALESCE((
            SELECT SUM(a2.kg_asignados) FROM asignaciones a2
            WHERE a2.lote_numero = a.lote_numero
              AND (a2.corrida_id = :c
                   OR a2.creado_en <= (CAST(:fecha_final AS timestamp) + interval '5 hours'))
        ), 0)
    END
"""
_SQL_BINES_SALDO_AL_CIERRE = """
    CASE WHEN CAST(:fecha_final AS timestamp) IS NULL THEN v.bines_saldo ELSE
        l.bines_totales - COALESCE((
            SELECT SUM(a2.bines_consumidos) FROM asignaciones a2
            WHERE a2.lote_numero = a.lote_numero
              AND (a2.corrida_id = :c
                   OR a2.creado_en <= (CAST(:fecha_final AS timestamp) + interval '5 hours'))
        ), 0)
    END
"""
_SQL_KG_CONSUMIDO_AL_CIERRE = """
    CASE WHEN CAST(:fecha_final AS timestamp) IS NULL THEN v.kg_consumidos ELSE
        COALESCE((
            SELECT SUM(a2.kg_asignados) FROM asignaciones a2
            WHERE a2.lote_numero = a.lote_numero
              AND (a2.corrida_id = :c
                   OR a2.creado_en <= (CAST(:fecha_final AS timestamp) + interval '5 hours'))
        ), 0)
    END
"""


@app.get("/api/corridas/{corrida_id}/reporte.pdf")
def reporte_corrida_pdf(corrida_id: int):
    """Genera el PDF de cuadre de una corrida: KPIs, lotes de MP consumidos,
    productos de salida y paradas - todo lo que hoy vive repartido en varias
    páginas, junto en un documento para imprimir o compartir."""
    with engine.connect() as conn:
        corrida = one(conn.execute(text("SELECT * FROM v_cuadre_corridas WHERE id = :id"), {"id": corrida_id}))
        if corrida is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")

        lotes = rows(conn.execute(
            text(
                f"""
                SELECT a.lote_numero, l.proveedor, a.tipo_almacen_origen, a.kg_asignados,
                       a.bines_consumidos, a.porcentaje_descuento, l.brix_recepcion, l.acidez, l.ratio,
                       ({_SQL_KG_SALDO_AL_CIERRE}) AS kg_saldo,
                       ({_SQL_BINES_SALDO_AL_CIERRE}) AS bines_saldo
                FROM asignaciones a
                JOIN lotes l ON l.numero = a.lote_numero
                JOIN v_saldo_lotes v ON v.numero = a.lote_numero
                WHERE a.corrida_id = :c
                ORDER BY a.creado_en ASC
                """
            ),
            {"c": corrida_id, "fecha_final": corrida.get("fecha_final")},
        ))
        # el saldo de cada lote es el que queda DESPUÉS de esta corrida según la secuencia de corridas (el mismo cálculo del Excel de
        # Trazabilidad), no el de la hora de cierre: así, cuando varias corridas trabajaron en paralelo, lo que una deja de un lote
        # es justo lo que recibe la siguiente. Los lotes derivados de PRE CC conservan su saldo actual.
        ff = corrida.get("fecha_final")
        tras = _saldo_tras_corrida(conn, corrida_id, ff.date() if hasattr(ff, "date") else date.today())
        for lo in lotes:
            t = tras.get(lo.get("lote_numero"))
            if t is not None:
                lo["kg_saldo"], lo["bines_saldo"] = t["kg_saldo"], t["bines_saldo"]
        productos = rows(conn.execute(
            text(
                "SELECT producto, tipo, tambores, peso_neto_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt "
                "FROM corrida_productos WHERE corrida_id = :c ORDER BY producto"
            ),
            {"c": corrida_id},
        ))
        # una parada compartida con otras corridas en paralelo sale en cada una; aquí se anota con cuáles
        tambien_en = (
            "(SELECT string_agg(c2.nombre, ' · ' ORDER BY c2.nombre) FROM paradas p2 JOIN corridas c2 ON c2.id = p2.corrida_id "
            "WHERE p2.grupo_id = p.grupo_id AND p2.id <> p.id) AS tambien_en,"
        ) if _asegurar_grupo_paradas() else ""
        paradas = rows(conn.execute(
            text(
                f"""
                SELECT p.hora_inicio, p.hora_fin, p.area_proceso, p.tipo_parada,
                       p.equipo_afectado, p.descripcion_falla, {tambien_en}
                       CASE WHEN p.hora_fin IS NULL THEN NULL
                            ELSE ROUND(EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60)
                       END AS duracion_minutos
                FROM paradas p WHERE p.corrida_id = :c ORDER BY p.hora_inicio ASC
                """
            ),
            {"c": corrida_id},
        ))
        mediciones = rows(conn.execute(
            text(
                """
                SELECT tanque, litros, brix_inicial, brix_final, acidez, ph,
                       ROUND(brix_final / acidez, 2) AS ratio
                FROM mediciones_tanque WHERE corrida_id = :c ORDER BY creado_en ASC
                """
            ),
            {"c": corrida_id},
        ))

    pdf_bytes = generar_reporte_pdf(corrida, lotes, productos, paradas, mediciones)
    nombre_archivo = f"cuadre-{corrida['nombre']}.pdf".replace(" ", "-").replace("/", "-")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{nombre_archivo}"',
            # Sin esto, el navegador puede quedarse con una copia vieja del PDF
            # para esta misma URL (mismo link "Reporte PDF" siempre) y mostrar
            # datos desactualizados aunque la corrida ya tenga registros nuevos
            # (ej. tanques medidos agregados después de la ultima vez que se abrio).
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/reporte-periodo.pdf")
def reporte_periodo_pdf(desde: str, hasta: str):
    """Resumen de producción de un rango de fechas: MP procesada, corridas,
    tipos de proceso, producto terminado, proveedores y paradas. Las corridas
    se agrupan por su fecha de inicio; `hasta` cuenta el día completo."""
    try:
        d_desde = datetime.strptime(desde, "%Y-%m-%d").date()
        d_hasta = datetime.strptime(hasta, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas no válidas. Utilice el formato AAAA-MM-DD.")
    if d_desde > d_hasta:
        raise HTTPException(status_code=400, detail="La fecha 'desde' no puede ser posterior a 'hasta'.")
    p = {"d": d_desde, "h": d_hasta + timedelta(days=1)}

    with engine.connect() as conn:
        corridas = rows(conn.execute(text(
            """
            SELECT v.*, c.rendimiento,
                   -- MP de fruta: sin los lotes derivados (producto PRE CC o reproceso que vuelve a entrar), para no contar dos veces la misma fruta
                   COALESCE((SELECT SUM(a.kg_asignados) FROM asignaciones a WHERE a.corrida_id = v.id AND a.lote_numero >= 0), 0) AS mp_fruta_kg
            FROM v_cuadre_corridas v JOIN corridas c ON c.id = v.id
            WHERE v.fecha_inicio >= :d AND v.fecha_inicio < :h
            ORDER BY v.fecha_inicio
            """
        ), p))
        productos = rows(conn.execute(text(
            """
            SELECT c.nombre AS corrida, p.producto, p.tipo, p.pt_kg, p.volumen_litros, p.cuenta_como_pt
            FROM corrida_productos p JOIN corridas c ON c.id = p.corrida_id
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h
            """
        ), p))
        proveedores = list(conn.execute(text(
            """
            SELECT l.proveedor, SUM(a.kg_asignados) AS kg
            FROM asignaciones a
            JOIN corridas c ON c.id = a.corrida_id
            JOIN lotes l ON l.numero = a.lote_numero
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h AND a.kg_asignados IS NOT NULL
              AND a.lote_numero >= 0  -- "MP entregada": un lote derivado (PreCC) es el mismo kg reprocesado, no una entrega nueva
            GROUP BY l.proveedor ORDER BY kg DESC LIMIT 12
            """
        ), p))
        paradas = rows(conn.execute(text(
            """
            SELECT p.hora_inicio, p.area_proceso, p.tipo_parada,
                   CASE WHEN p.hora_fin IS NULL THEN 0
                        ELSE EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60 END AS minutos
            FROM paradas p JOIN corridas c ON c.id = p.corrida_id
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h
            ORDER BY p.hora_inicio
            """
        ), p))

    pdf_bytes = generar_reporte_periodo_pdf(d_desde, d_hasta, corridas, productos, proveedores, paradas)
    nombre = f"resumen-{d_desde.strftime('%Y%m%d')}-a-{d_hasta.strftime('%Y%m%d')}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{nombre}"',
            "Cache-Control": "no-store",
        },
    )


def _periodo_dashboard(desde: Optional[str], hasta: Optional[str], primera, hoy, tope=None):
    """Lee el período pedido (AAAA-MM-DD). Sin fechas: desde la primera corrida de la campaña hasta hoy (o hasta el último día de la
    campaña, `tope`, si ya terminó)."""
    try:
        d = datetime.strptime(desde, "%Y-%m-%d").date() if desde else (primera or hoy)
        h = datetime.strptime(hasta, "%Y-%m-%d").date() if hasta else (min(hoy, tope) if tope else hoy)
        if not desde and d > h:
            d = h
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas no válidas. Utilice el formato AAAA-MM-DD.")
    if d > h:
        raise HTTPException(status_code=400, detail="La fecha «desde» no puede ser posterior a «hasta».")
    if (h - d).days > 1100:
        raise HTTPException(status_code=400, detail="El período es demasiado largo. Elija un rango de hasta tres años.")
    return d, h


@app.get("/api/dashboard/produccion")
def dashboard_produccion(desde: Optional[str] = None, hasta: Optional[str] = None, tipo: Optional[str] = None,
                         camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
    """Panel de producción ya agregado (totales, series, comparación con el período anterior). Ver dashboard.py."""
    if tipo is not None and tipo not in (*dashboard.TIPOS, dashboard.OTRO):
        raise HTTPException(status_code=400, detail="Tipo de proceso no válido.")
    hoy = ahora_peru().date()
    cd, ch = _ventana_campana(camp_desde, camp_hasta)
    camp = {"cd": cd, "ch": ch}
    with engine.connect() as conn:
        lim = conn.execute(text(f"SELECT MIN(fecha_inicio) AS p, MAX(fecha_inicio) AS u FROM corridas WHERE {_sql_campana('fecha_inicio')}"), camp).fetchone()
        primera = lim.p.date() if lim and lim.p else None
        ultima = lim.u.date() if lim and lim.u else None
        d, h = _periodo_dashboard(desde, hasta, primera, hoy, ch)
        ant_d, _ = dashboard.ventana_anterior(d, h)
        p = {"d": ant_d, "h": h + timedelta(days=1), "d_act": d}
        corridas = rows(conn.execute(text(
            f"""
            SELECT v.*, c.rendimiento,
                   -- MP de fruta: sin los lotes derivados (producto PRE CC o reproceso que vuelve a entrar), para no contar dos veces la misma fruta
                   COALESCE((SELECT SUM(a.kg_asignados) FROM asignaciones a WHERE a.corrida_id = v.id AND a.lote_numero >= 0), 0) AS mp_fruta_kg
            FROM v_cuadre_corridas v JOIN corridas c ON c.id = v.id
            WHERE v.fecha_inicio >= :d AND v.fecha_inicio < :h AND {_sql_campana('v.fecha_inicio')}
            """
        ), {"d": p["d"], "h": p["h"], **camp}))
        productos = rows(conn.execute(text(
            f"""
            SELECT p.corrida_id, p.tipo, p.pt_kg, p.volumen_litros, p.cuenta_como_pt
            FROM corrida_productos p JOIN corridas c ON c.id = p.corrida_id
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h AND {_sql_campana('c.fecha_inicio')}
            """
        ), {"d": p["d"], "h": p["h"], **camp}))
        paradas = rows(conn.execute(text(
            f"""
            SELECT p.corrida_id, p.hora_inicio, p.hora_fin, p.area_proceso, p.tipo_parada
            FROM paradas p JOIN corridas c ON c.id = p.corrida_id
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h AND {_sql_campana('c.fecha_inicio')}
            """
        ), {"d": p["d"], "h": p["h"], **camp}))
        proveedores = rows(conn.execute(text(
            f"""
            SELECT a.corrida_id, l.proveedor, SUM(a.kg_asignados) AS kg
            FROM asignaciones a
            JOIN corridas c ON c.id = a.corrida_id
            JOIN lotes l ON l.numero = a.lote_numero
            WHERE c.fecha_inicio >= :d AND c.fecha_inicio < :h AND {_sql_campana('c.fecha_inicio')} AND a.kg_asignados IS NOT NULL
              AND a.lote_numero >= 0  -- "MP entregada": un lote derivado es el mismo kg reprocesado, no una entrega nueva
            GROUP BY a.corrida_id, l.proveedor
            """
        ), {"d": p["d_act"], "h": p["h"], **camp}))
        # todas las corridas anteriores al período: de ellas sale la «última corrida del mismo tipo» para comparar el rendimiento
        corridas_previas = rows(conn.execute(text(
            f"""
            SELECT v.id, v.nombre, v.fecha_inicio, v.fecha_final, v.mp_kg_objetivo, v.kg_asignados_total, c.tipo_proceso, c.rendimiento,
                   COALESCE((SELECT SUM(a.kg_asignados) FROM asignaciones a WHERE a.corrida_id = v.id AND a.lote_numero >= 0), 0) AS mp_fruta_kg
            FROM v_cuadre_corridas v JOIN corridas c ON c.id = v.id
            WHERE v.fecha_inicio < :d_act AND {_sql_campana('v.fecha_inicio')}
            """
        ), {"d_act": d, **camp}))
        productos_previos = rows(conn.execute(text(
            f"""
            SELECT p.corrida_id, p.tipo, p.pt_kg, p.volumen_litros, p.cuenta_como_pt
            FROM corrida_productos p JOIN corridas c ON c.id = p.corrida_id
            WHERE c.fecha_inicio < :d_act AND {_sql_campana('c.fecha_inicio')}
            """
        ), {"d_act": d, **camp}))
    limites = {"primera": primera.isoformat() if primera else None, "ultima": ultima.isoformat() if ultima else None, "hoy": hoy.isoformat()}
    return dashboard.armar_produccion(corridas, productos, paradas, proveedores, d, h, tipo, limites, corridas_previas, productos_previos)


@app.get("/api/dashboard/stock")
def dashboard_stock(desde: Optional[str] = None, hasta: Optional[str] = None, camp_desde: Optional[str] = None, camp_hasta: Optional[str] = None):
    """Panel de stock y lotes: lo que hay en planta hoy + la MP recibida del período con su calidad. Ver dashboard.py."""
    hoy = ahora_peru().date()
    cd, ch = _ventana_campana(camp_desde, camp_hasta)
    with engine.connect() as conn:
        lim = conn.execute(text(f"SELECT MIN(fecha_ingreso) AS p, MAX(fecha_ingreso) AS u FROM lotes WHERE numero >= 0 AND {_sql_campana('fecha_ingreso')}"), {"cd": cd, "ch": ch}).fetchone()
        primera = lim.p if lim and lim.p else None
        ultima = lim.u if lim and lim.u else None
        d, h = _periodo_dashboard(desde, hasta, primera, hoy, ch)
        lotes = rows(conn.execute(text("SELECT * FROM v_saldo_lotes WHERE numero >= 0")))
    limites = {"primera": primera.isoformat() if primera else None, "ultima": ultima.isoformat() if ultima else None, "hoy": hoy.isoformat()}
    return dashboard.armar_stock(lotes, d, h, hoy, limites)


def _secuencia_corridas(conn) -> list:
    """Ids de todas las corridas, de la más antigua a la más reciente. Si el usuario ordenó la lista de «Corridas» a mano
    se respeta ese orden (la lista se ve de la más reciente arriba a la más antigua abajo); las corridas que todavía no
    tienen lugar elegido son las nuevas y van al final, por fecha de inicio."""
    if _asegurar_orden_corridas():
        filas = conn.execute(text(
            "SELECT c.id, c.fecha_inicio, o.posicion FROM corridas c LEFT JOIN corridas_orden o ON o.corrida_id = c.id")).fetchall()
    else:
        filas = [(f.id, f.fecha_inicio, None) for f in conn.execute(text("SELECT id, fecha_inicio FROM corridas")).fetchall()]
    con = sorted((f for f in filas if f[2] is not None), key=lambda f: -f[2])
    sin = sorted((f for f in filas if f[2] is None), key=lambda f: (f[1], f[0]))
    return [f[0] for f in con] + [f[0] for f in sin]


def _secuencia_con_principal_al_final(seq, ids, tipos):
    """Reordena las corridas `ids` dentro de la secuencia `seq`: primero las que no son JSA/JCC (p. ej. ICEGEN) y al final la
    JSA/JCC, ocupando los mismos lugares que tenían. `tipos` = {id: tipo de proceso}. Devuelve (ids en el nuevo orden, secuencia nueva)."""
    posicion = lambda i: seq.index(i) if i in seq else len(seq)
    es_principal = lambda i: (tipos.get(i) or "").strip().upper().startswith(("JSA", "JCC"))
    orden = sorted(ids, key=lambda i: (es_principal(i), posicion(i)))
    nueva = list(seq)
    for lugar, i in zip(sorted(posicion(i) for i in ids), orden):
        if lugar < len(nueva):
            nueva[lugar] = i
    return orden, nueva


def _ordenar_corridas_del_reparto(conn, ids):
    """Al aplicar un reparto deja sus corridas en ese orden dentro de la lista de «Corridas» (las que no son JSA/JCC primero y la
    JSA/JCC al final), para que el saldo de los lotes y el cuadro de stock final sean los mismos en el Excel, el PDF y la lista.
    Si el orden ya era ese, no se toca nada."""
    if not _asegurar_orden_corridas():
        return
    seq = _secuencia_corridas(conn)
    tipos = {f.id: f.tipo_proceso for f in conn.execute(
        text("SELECT id, tipo_proceso FROM corridas WHERE id = ANY(:ids)"), {"ids": list(ids)}).fetchall()}
    _, nueva = _secuencia_con_principal_al_final(seq, list(ids), tipos)
    if nueva == seq:
        return
    de_arriba_a_abajo = nueva[::-1]          # la lista se guarda de arriba (la más reciente) hacia abajo (la más antigua)
    conn.execute(text("DELETE FROM corridas_orden"))
    conn.execute(
        text(
            "INSERT INTO corridas_orden (corrida_id, posicion) "
            "SELECT t.i, t.p FROM unnest(CAST(:ids AS integer[]), CAST(:ps AS integer[])) AS t(i, p) "
            "WHERE EXISTS (SELECT 1 FROM corridas c WHERE c.id = t.i)"
        ),
        {"ids": de_arriba_a_abajo, "ps": list(range(1, len(de_arriba_a_abajo) + 1))},
    )


def _saldo_tras_corrida(conn, corrida_id: int, fecha_corte, seq=None):
    """Saldo de cada lote DESPUÉS de esta corrida, siguiendo la secuencia de corridas: peso neto menos lo que consumieron
    esta corrida y todas las anteriores (las posteriores todavía no lo habían consumido). Así lo que una corrida deja
    de un lote es justo el stock con el que empieza la siguiente, también cuando varias corridas trabajaron en paralelo.
    Devuelve {numero: {...}} de los lotes de MP (número positivo) que ya habían llegado a `fecha_corte`.
    `seq` permite pasar otra secuencia (la del libro de Excel de un reparto); por defecto, la de la lista de «Corridas»."""
    seq = seq if seq is not None else _secuencia_corridas(conn)
    previas = seq[: seq.index(corrida_id) + 1] if corrida_id in seq else [corrida_id]
    # lo consumido antes de esta corrida (las anteriores en la secuencia) y lo consumido por esta corrida, por separado
    antes, esta = {}, {}
    for r in conn.execute(text(
        "SELECT lote_numero, (corrida_id = :c) AS es_esta, COALESCE(SUM(kg_asignados), 0) AS kg, COALESCE(SUM(bines_consumidos), 0) AS bines "
        "FROM asignaciones WHERE corrida_id = ANY(:ids) AND lote_numero > 0 GROUP BY lote_numero, (corrida_id = :c)"),
        {"ids": previas, "c": corrida_id}):
        (esta if r.es_esta else antes)[r.lote_numero] = (float(r.kg), float(r.bines))
    res = {}
    for l in conn.execute(text(
        "SELECT numero, proveedor, procedencia, fecha_ingreso, peso_neto_kg, bines_totales, kg_saldo, estado_actual "
        "FROM v_saldo_lotes WHERE numero > 0")).fetchall():
        if l.fecha_ingreso is not None and l.fecha_ingreso > fecha_corte:
            continue
        kg_antes, bines_antes = antes.get(l.numero, (0.0, 0.0))
        kg_esta, bines_esta = esta.get(l.numero, (0.0, 0.0))
        peso = float(l.peso_neto_kg or 0)
        inicial = peso - kg_antes          # lo que le quedaba al lote al empezar esta corrida (el saldo de la anterior)
        res[l.numero] = {
            "numero": l.numero, "proveedor": l.proveedor, "procedencia": l.procedencia, "fecha_ingreso": l.fecha_ingreso,
            "peso_neto_kg": peso, "saldo_inicial_kg": inicial, "kg_consumidos": kg_esta, "kg_saldo": inicial - kg_esta,
            "bines_totales": l.bines_totales,
            "bines_saldo": (float(l.bines_totales) - bines_antes - bines_esta) if l.bines_totales is not None else None,
            # un lote que la hoja de planta ya dio por procesado pero que en la app conserva un saldo suelto es "ruido": no es stock real
            "es_stock": (l.estado_actual or "").strip().upper() in ("EN PROCESO", "EN ESPERA") or float(l.kg_saldo or 0) <= 0.01,
        }
    return res


def _stock_de_cierre_por_secuencia(conn, corrida_id: int, fecha_final) -> float:
    """Stock de planta que queda AL TERMINAR esta corrida: peso de cada lote menos lo consumido por esta corrida y por todas las
    anteriores en la secuencia de «Corridas». Cuenta el consumo según el orden de las corridas y no según CUÁNDO se registró,
    así la foto sale igual aunque los datos de la corrida (o de las anteriores) se carguen días después de cerrarla.
    `fecha_final` es la hora de cierre (datetime o texto «2026-11-20T01:15»)."""
    fin = fecha_final if isinstance(fecha_final, datetime) else _instante(fecha_final, "hora de fin")
    tras = _saldo_tras_corrida(conn, corrida_id, fin.date())
    return round(sum(t["kg_saldo"] for t in tras.values() if t["es_stock"] and t["kg_saldo"] > 0.01), 2)


def _datos_trazabilidad(corrida_id: int, seq=None) -> dict:
    """Reúne los datos de UNA corrida para el Excel de Trazabilidad de planta:
    encabezado de fechas, tabla de lotes de MP con totales, bloque de resumen
    (MP kg, rendimiento, masa de jugo simple, ratio...) y saldos por lote.
    Lo que la app no guarda (GRP, N° Guía, descuentos por brix, cáscara/semilla,
    GNC) sale en blanco para llenarlo a mano al cierre."""
    with engine.connect() as conn:
        corrida = one(conn.execute(text(
            """
            SELECT v.*, c.tipo_proceso, c.brix_promedio_tk, c.rendimiento, c.fecha_proceso_ref
            FROM v_cuadre_corridas v JOIN corridas c ON c.id = v.id
            WHERE v.id = :id
            """
        ), {"id": corrida_id}))
        if corrida is None:
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")

        # mismo criterio que el reporte PDF: si esta corrida ya está cerrada,
        # el saldo de sus lotes queda congelado a la fecha de cierre - no
        # sigue bajando cuando una corrida posterior consume el resto del
        # mismo lote (ver _SQL_..._AL_CIERRE más arriba).
        lotes = rows(conn.execute(text(
            f"""
            SELECT a.lote_numero, a.kg_asignados, a.bines_consumidos, a.brix_produccion, a.porcentaje_descuento,
                   a.tipo_almacen_origen, a.fecha_proceso,
                   l.proveedor, l.procedencia, l.guia, l.fecha_ingreso, l.brix_recepcion,
                   l.peso_neto_kg, l.bines_totales,
                   ({_SQL_KG_SALDO_AL_CIERRE}) AS kg_saldo,
                   ({_SQL_BINES_SALDO_AL_CIERRE}) AS bines_saldo,
                   ({_SQL_KG_CONSUMIDO_AL_CIERRE}) AS kg_consumidos,
                   v.estado_actual
            FROM asignaciones a
            JOIN lotes l ON l.numero = a.lote_numero
            LEFT JOIN v_saldo_lotes v ON v.numero = a.lote_numero
            WHERE a.corrida_id = :c
            ORDER BY a.lote_numero
            """
        ), {"c": corrida_id, "fecha_final": corrida.get("fecha_final")}))
        productos = rows(conn.execute(text(
            "SELECT producto, tipo, tambores, peso_neto_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt "
            "FROM corrida_productos WHERE corrida_id = :c ORDER BY producto"
        ), {"c": corrida_id}))
        mediciones = rows(conn.execute(text(
            "SELECT litros, brix_inicial, brix_final FROM mediciones_tanque "
            "WHERE corrida_id = :c ORDER BY creado_en"
        ), {"c": corrida_id}))
        # todo el stock de MP con saldo disponible (mismo criterio que el
        # reporte de stock) - el módulo lo parte en dos: lo que dejó ESTA
        # corrida (saldo parcial) y los demás lotes completos que siguen en piso.
        # No incluye lotes derivados (PRE CC) ya en saldo 0 aquí - esos se
        # agregan aparte más abajo, solo si esta corrida los consumió, para
        # no arrastrar lotes derivados viejos sin ninguna relación con ella.
        # Los lotes de MP (número positivo) se muestran con el saldo que queda DESPUÉS de esta corrida según la
        # secuencia de corridas (ver _saldo_tras_corrida); los derivados de PRE CC (número negativo) siguen con su saldo actual.
        stock = rows(conn.execute(text(
            """
            SELECT numero, proveedor, procedencia, fecha_ingreso, peso_neto_kg,
                   kg_consumidos, kg_saldo, bines_saldo, bines_totales, estado_actual
            FROM v_saldo_lotes
            WHERE numero < 0
              AND kg_saldo > 0.01
              AND UPPER(TRIM(estado_actual)) IN ('EN PROCESO', 'EN ESPERA')
            ORDER BY numero
            """
        )))
        ff = corrida.get("fecha_final")
        fecha_corte = ff.date() if hasattr(ff, "date") else date.today()
        tras = _saldo_tras_corrida(conn, corrida_id, fecha_corte, seq)

    for lo in lotes:                        # los lotes de esta corrida: saldo y procesado hasta esta corrida
        t = tras.get(lo.get("lote_numero"))
        if t is not None:
            lo["kg_saldo"], lo["kg_consumidos"], lo["bines_saldo"] = t["kg_saldo"], t["kg_consumidos"], t["bines_saldo"]
            lo["saldo_inicial_kg"] = t["saldo_inicial_kg"]
    stock += [t for t in tras.values() if t["kg_saldo"] > 0.01 and t["es_stock"]]
    stock.sort(key=lambda s: s["numero"])
    corrida["saldo_por_secuencia"] = True
    return {"corrida": corrida, "lotes": lotes, "productos": productos, "mediciones": mediciones, "stock": stock}


def _respuesta_xlsx(contenido: bytes, nombre: str) -> Response:
    nombre = re.sub(r'[\\/:*?"<>|\s]+', "-", nombre)
    return Response(
        content=contenido,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{nombre}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/corridas/{corrida_id}/trazabilidad.xlsx")
def trazabilidad_corrida_xlsx(corrida_id: int):
    """Excel de Trazabilidad de UNA corrida (una hoja, con sus cuadros de stock)."""
    d = _datos_trazabilidad(corrida_id)
    contenido = generar_trazabilidad_xlsx(d["corrida"], d["lotes"], d["productos"], d["mediciones"], d["stock"])
    return _respuesta_xlsx(contenido, f"trazabilidad-{d['corrida']['nombre']}.xlsx")


@app.get("/api/trazabilidad.xlsx")
def trazabilidad_varias_corridas_xlsx(corridas: str):
    """UN solo Excel con varias corridas (por ejemplo, las de un reparto de lotes), una por hoja. La JSA/JCC va en la última
    hoja y es la única que lleva los cuadros de stock final; el saldo de los lotes se arrastra de una hoja a la siguiente."""
    try:
        ids = sorted({int(x) for x in corridas.split(",") if x.strip()})
    except ValueError:
        raise HTTPException(status_code=400, detail="Las corridas indicadas no son válidas.")
    if not ids:
        raise HTTPException(status_code=400, detail="Indique al menos una corrida.")
    if len(ids) > 12:
        raise HTTPException(status_code=400, detail="Se pueden exportar hasta 12 corridas a la vez.")
    with engine.connect() as conn:
        seq = _secuencia_corridas(conn)
        tipos = {f.id: (f.tipo_proceso or "").strip().upper() for f in conn.execute(
            text("SELECT id, tipo_proceso FROM corridas WHERE id = ANY(:ids)"), {"ids": ids}).fetchall()}
    faltan = [i for i in ids if i not in tipos]
    if faltan:
        raise HTTPException(status_code=404, detail="Corrida no encontrada.")
    # las líneas que no son JSA/JCC (p. ej. ICEGEN) van primero y la JSA/JCC al final: así el cuadro de stock final queda en la
    # última hoja; el saldo de cada lote se arrastra en ese orden de hojas
    ids, seq_grupo = _secuencia_con_principal_al_final(seq, ids, tipos)
    hojas = [_datos_trazabilidad(i, seq_grupo) for i in ids]
    contenido = generar_trazabilidad_grupo_xlsx(hojas)
    primera, ultima = hojas[0]["corrida"]["nombre"], hojas[-1]["corrida"]["nombre"]
    return _respuesta_xlsx(contenido, f"trazabilidad-{primera}.xlsx" if len(hojas) == 1 else f"trazabilidad-{primera}-a-{ultima}.xlsx")


class NuevoProductoCorrida(BaseModel):
    producto: str
    tipo: str = "salida"  # "salida" = lo que produjo esta corrida; "entrada" = insumo metido desde afuera (ej. reposición para subir Brix)
    tambores: Optional[float] = None  # normalmente entero, pero a veces queda un tambor a medio llenar (ej. 3.5)
    peso_neto_tambor_kg: Optional[float] = None
    pt_kg: Optional[float] = None
    volumen_litros: Optional[float] = None  # se carga directo (medido/conocido), no se calcula con un factor
    cuenta_como_pt: bool = True  # en "salida": si cuenta como PT (desmarcar para enjuague, saldo de tambor sin completar, etc.). En "entrada": mismo checkbox, pero significa "¿se descuenta del total de la corrida?" - un insumo puesto solo para ajustar Brix/Ratio puede no deber restarse del total reportado
    observaciones: Optional[str] = ""


def _normalizar_producto(p: NuevoProductoCorrida):
    """Valida el nombre y calcula pt_kg si no vino directo. cuenta_como_pt se
    guarda tal cual venga del checkbox - los reportes son los que le dan un
    significado distinto según tipo (¿cuenta como PT? en salida, ¿se
    descuenta del total? en entrada) - ver _cuenta_como_pt/_aplica_descuento
    en reporte_corrida.py. Un "entrada" nunca cuenta como PT sin importar
    esta marca, eso lo sigue forzando el reporte, no el guardado."""
    producto = p.producto.strip()
    if not producto:
        raise HTTPException(status_code=400, detail="El nombre del producto no puede estar vacío.")
    if p.tipo not in ("salida", "entrada"):
        raise HTTPException(status_code=400, detail="Tipo no válido. Debe ser «salida» o «entrada».")
    pt_kg = p.pt_kg
    if pt_kg is None and p.tambores and p.peso_neto_tambor_kg:
        pt_kg = p.tambores * p.peso_neto_tambor_kg
    return producto, pt_kg, p.cuenta_como_pt


@app.post("/api/corridas/{corrida_id}/productos")
def guardar_producto_corrida(corrida_id: int, p: NuevoProductoCorrida):
    producto, pt_kg, cuenta_pt = _normalizar_producto(p)
    try:
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    INSERT INTO corrida_productos
                        (corrida_id, producto, tipo, tambores, peso_neto_tambor_kg, pt_kg, volumen_litros, cuenta_como_pt, observaciones)
                    VALUES
                        (:corrida_id, :producto, :tipo, :tambores, :peso_tambor, :pt_kg, :volumen, :cuenta_pt, :obs)
                    ON CONFLICT (corrida_id, producto) DO UPDATE SET
                        tipo = EXCLUDED.tipo,
                        tambores = EXCLUDED.tambores,
                        peso_neto_tambor_kg = EXCLUDED.peso_neto_tambor_kg,
                        pt_kg = EXCLUDED.pt_kg,
                        volumen_litros = EXCLUDED.volumen_litros,
                        cuenta_como_pt = EXCLUDED.cuenta_como_pt,
                        observaciones = EXCLUDED.observaciones
                    RETURNING id
                    """
                ),
                {
                    "corrida_id": corrida_id,
                    "producto": producto,
                    "tipo": p.tipo,
                    "tambores": p.tambores,
                    "peso_tambor": p.peso_neto_tambor_kg,
                    "pt_kg": pt_kg,
                    "volumen": p.volumen_litros,
                    "cuenta_pt": cuenta_pt,
                    "obs": p.observaciones,
                },
            )
            new_id = result.scalar()
        return {"id": new_id, "ok": True}
    except Exception as e:
        raise _error_http(e)


@app.post("/api/corridas/{corrida_id}/productos/{producto_id}")
def editar_producto_corrida(corrida_id: int, producto_id: int, p: NuevoProductoCorrida):
    """Corrige un producto/insumo ya registrado (nombre, tipo, tambores, peso,
    volumen o si cuenta como PT) - antes la única forma de "editar" era
    borrarlo y volver a crearlo, o adivinar que reescribir el mismo nombre
    lo actualizaba (upsert por nombre, fácil de fallar con un typo)."""
    producto, pt_kg, cuenta_pt = _normalizar_producto(p)
    try:
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE corrida_productos
                    SET producto = :producto, tipo = :tipo, tambores = :tambores, peso_neto_tambor_kg = :peso_tambor,
                        pt_kg = :pt_kg, volumen_litros = :volumen, cuenta_como_pt = :cuenta_pt,
                        observaciones = :obs
                    WHERE id = :id AND corrida_id = :corrida_id
                    RETURNING id
                    """
                ),
                {
                    "id": producto_id,
                    "corrida_id": corrida_id,
                    "producto": producto,
                    "tipo": p.tipo,
                    "tambores": p.tambores,
                    "peso_tambor": p.peso_neto_tambor_kg,
                    "pt_kg": pt_kg,
                    "volumen": p.volumen_litros,
                    "cuenta_pt": cuenta_pt,
                    "obs": p.observaciones,
                },
            )
            if result.scalar() is None:
                raise HTTPException(status_code=404, detail="Producto no encontrado.")
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)
    return {"ok": True}


@app.delete("/api/corridas/{corrida_id}/productos/{producto_id}")
def eliminar_producto_corrida(corrida_id: int, producto_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM corrida_productos WHERE id = :id AND corrida_id = :c RETURNING id"),
            {"id": producto_id, "c": corrida_id},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Producto no encontrado.")
    return {"ok": True}


# ---------------------------------------------------------------------------
# asignaciones (registrar consumo)
# ---------------------------------------------------------------------------
def bines_disponibles(conn, lote_numero: int, excluir_asignacion_id: Optional[int] = None):
    """(bines_totales, bines_disponibles) de un lote. bines_disponibles ya sumó
    de vuelta los bines de la propia asignación que se está editando (si
    aplica) - mismo criterio que el trigger de saldo en kg, que excluye la
    fila propia. El trigger de la base solo protege el saldo en KG; los
    bines se validan aquí porque son un conteo aparte (kg y bines pueden
    desalinearse si alguien ajusta el kg sugerido a mano)."""
    row = conn.execute(
        text("SELECT bines_totales, bines_saldo FROM v_saldo_lotes WHERE numero = :n"),
        {"n": lote_numero},
    ).mappings().first()
    if row is None or row["bines_totales"] is None:
        return (None, None)
    disponibles = row["bines_saldo"] or 0
    if excluir_asignacion_id is not None:
        propios = conn.execute(
            text("SELECT COALESCE(bines_consumidos, 0) FROM asignaciones WHERE id = :id"),
            {"id": excluir_asignacion_id},
        ).scalar()
        disponibles += propios or 0
    return (row["bines_totales"], disponibles)


def _sync_lote_derivado_pre_cc(conn, lote_numero: int):
    """Cuando un lote real (numero positivo) alimenta una corrida de tipo
    "PRE CC", ese kg no se pierde - se puede volver a usar de a poco en
    otras corridas como MMPP para subir Brix/Ratio (según el proceso de planta:
    "se añade con el lote y una cantidad de la corrida del pre cc"). Pero
    para cuando eso pasa, el lote original ya suele estar en 0 de saldo
    (se gastó aparte, en corridas normales) - por eso ese kg necesita su
    propio saldo independiente, sin inventar un número de lote nuevo y
    confuso: se usa el mismo número en negativo (numero -> -numero) como
    un "lote derivado". El front-end nunca muestra el número negativo tal
    cual - siempre el valor absoluto con una etiqueta "PRE CC" al lado.

    Se recalcula desde cero cada vez (no se suma incremental) para que
    nunca se desincronice si se edita o borra una asignación a PRE CC."""
    if lote_numero is None or lote_numero <= 0:
        return  # los lotes derivados (numero negativo) no tienen derivado propio
    total = conn.execute(
        text(
            """
            SELECT COALESCE(SUM(a.kg_asignados), 0)
            FROM asignaciones a
            JOIN corridas c ON c.id = a.corrida_id
            WHERE a.lote_numero = :n AND c.tipo_proceso = 'PRE CC' AND a.kg_asignados IS NOT NULL
            """
        ),
        {"n": lote_numero},
    ).scalar()
    total = float(total or 0)
    derivado_numero = -lote_numero
    existe = conn.execute(text("SELECT 1 FROM lotes WHERE numero = :n"), {"n": derivado_numero}).scalar()
    if total <= 0:
        if existe:
            # si ya se usó algo del derivado en otra corrida, no se puede
            # borrar sin romper esas asignaciones - se deja en 0 (saldo
            # cerrado) en vez de forzar el borrado.
            conn.execute(
                text("DELETE FROM lotes WHERE numero = :n AND NOT EXISTS (SELECT 1 FROM asignaciones WHERE lote_numero = :n)"),
                {"n": derivado_numero},
            )
        return
    original = conn.execute(
        text("SELECT proveedor, procedencia, brix_recepcion, acidez, ratio FROM lotes WHERE numero = :n"),
        {"n": lote_numero},
    ).mappings().first()
    if existe:
        # nunca bajar el peso neto por debajo de lo que el derivado YA
        # tiene consumido en otras corridas - evitaría que el trigger de
        # saldo lo deje en negativo si alguien edita la asignación de PRE
        # CC hacia abajo después de que ya se usó parte del derivado.
        ya_consumido = conn.execute(
            text("SELECT COALESCE(SUM(kg_asignados), 0) FROM asignaciones WHERE lote_numero = :n"),
            {"n": derivado_numero},
        ).scalar()
        nuevo_peso = max(total, float(ya_consumido or 0))
        conn.execute(text("UPDATE lotes SET peso_neto_kg = :p WHERE numero = :n"), {"p": nuevo_peso, "n": derivado_numero})
    else:
        conn.execute(
            text(
                """
                INSERT INTO lotes
                    (numero, proveedor, procedencia, fecha_ingreso, tipo_almacen, peso_neto_kg,
                     brix_recepcion, acidez, ratio, estado_manual, lote_origen_numero)
                VALUES
                    (:n, :prov, :proc, CURRENT_DATE, 'SILO', :peso, :brix, :acidez, :ratio, 'EN ESPERA', :origen)
                """
            ),
            {
                "n": derivado_numero,
                "prov": original["proveedor"] if original else "PRE CC",
                "proc": original["procedencia"] if original else None,
                "peso": total,
                "brix": original["brix_recepcion"] if original else None,
                "acidez": original["acidez"] if original else None,
                "ratio": original["ratio"] if original else None,
                "origen": lote_numero,
            },
        )


def _marcar_estado_por_consumo(conn, lote_numero: int):
    """Se llama SIEMPRE que se crea, corrige o BORRA un consumo. Antes esto
    ponía "EN PROCESO" a ciegas, sin importar si esa misma asignación dejaba
    el lote en 0 kg de saldo - un lote que se termina de golpe se quedaba
    pegado en "En proceso" para siempre, porque nada más volvía a tocar
    estado_manual después. Y como estado_manual TAPA a estado_fuente (el
    Sheet de Trazabilidad), la sincronización automática de cada 20 min no
    lo arreglaba sola aunque el Sheet sí dijera "Procesado" del otro lado -
    Se observó ("el sincronizador jala de Drive y lo pone en proceso
    de nuevo"). Ahora se recalcula el saldo real después del cambio y se
    guarda el estado que corresponde de verdad.

    Si al lote ya no le queda NINGUNA asignación (se borró la única que
    tenía), no tiene sentido dejarlo con un override "EN PROCESO" ni
    "PROCESADO" a la fuerza - se le quita el override (estado_manual=NULL)
    para que vuelva a mandar estado_fuente, el de la hoja de Trazabilidad
    (normalmente "En espera" si nunca se había tocado). Caso real: se anotó
    un lote, se borró, y se quedó pegado en "En proceso"."""
    tiene_asignaciones = conn.execute(
        text("SELECT 1 FROM asignaciones WHERE lote_numero = :n LIMIT 1"), {"n": lote_numero}
    ).scalar()
    if not tiene_asignaciones:
        conn.execute(text("UPDATE lotes SET estado_manual = NULL WHERE numero = :n"), {"n": lote_numero})
        return
    saldo = conn.execute(
        text("SELECT kg_saldo FROM v_saldo_lotes WHERE numero = :n"), {"n": lote_numero}
    ).scalar()
    nuevo_estado = "PROCESADO" if saldo is not None and float(saldo) <= 0.01 else "EN PROCESO"
    conn.execute(
        text("UPDATE lotes SET estado_manual = :v WHERE numero = :n"),
        {"v": nuevo_estado, "n": lote_numero},
    )


class NuevaAsignacion(BaseModel):
    lote_numero: int
    corrida_id: int
    turno: str
    tipo_almacen_origen: str
    kg_asignados: Optional[float] = None  # None = "kg pendiente" (ver comentario en schema.sql)
    bines_consumidos: Optional[int] = None
    porcentaje_descuento: Optional[float] = None  # % descuento a brix 10.5°B de este lote - solo informativo, no resta del saldo
    observaciones: Optional[str] = ""


TOLERANCIA_KG_SALDO = Decimal("1")      # diferencia de kg que se perdona al cuadrar un consumo con el saldo exacto del lote


def _ajustar_kg_a_saldo(conn, lote_numero: int, kg, bines=None, excluir_asignacion_id=None):
    """Cuadra el consumo con el saldo exacto del lote. Calcular el kg como «bines × kg por bin» deja decimales de más o de menos
    (12,000.05 contra 12,000) y bastaba ese resto para que el sistema rechazara el consumo. Dos casos, con tolerancia de 1 kg:
      - se pasa del saldo por unos centésimos: se baja al saldo exacto;
      - lo que sobraría es menos de 1 kg y el consumo termina el lote (es de silo, o se llevan todos los bines que quedan):
        se toma todo el saldo, para que el lote quede en 0 y «Procesado» en vez de colgado con un resto de decimales.
    Devuelve (kg_final, se_ajustó). `kg` None («kg pendiente») no se toca."""
    if kg is None:
        return kg, False
    lote = conn.execute(
        text(
            "SELECT l.peso_neto_kg AS peso, l.bines_totales AS bt, "
            "       COALESCE((SELECT SUM(a.kg_asignados) FROM asignaciones a WHERE a.lote_numero = l.numero "
            "                  AND (CAST(:ex AS integer) IS NULL OR a.id <> CAST(:ex AS integer))), 0) AS usado_kg, "
            "       COALESCE((SELECT SUM(a.bines_consumidos) FROM asignaciones a WHERE a.lote_numero = l.numero "
            "                  AND (CAST(:ex AS integer) IS NULL OR a.id <> CAST(:ex AS integer))), 0) AS usado_bines "
            "FROM lotes l WHERE l.numero = :n"
        ),
        {"n": lote_numero, "ex": excluir_asignacion_id},
    ).mappings().first()
    if lote is None or lote["peso"] is None:
        return kg, False
    disponible = Decimal(lote["peso"]) - Decimal(lote["usado_kg"])
    pedido = Decimal(str(kg))
    if pedido > disponible and pedido - disponible <= TOLERANCIA_KG_SALDO:
        return float(disponible), True
    if Decimal("0") < disponible - pedido <= TOLERANCIA_KG_SALDO:
        termina_lote = lote["bt"] is None or (bines is not None and int(lote["bt"]) - int(lote["usado_bines"]) - int(bines) <= 0)
        if termina_lote and (lote["bt"] is not None or bines is None):
            return float(disponible), True
    return kg, False


@app.post("/api/asignaciones")
def crear_asignacion(a: NuevaAsignacion):
    if a.kg_asignados is not None and a.kg_asignados <= 0:
        raise HTTPException(status_code=400, detail="El peso a asignar debe ser mayor a 0.")
    try:
        with engine.begin() as conn:
            # Un mismo lote no puede quedar registrado 2 veces en la misma
            # corrida - antes no había ninguna validación y era fácil
            # duplicarlo sin darse cuenta (typeas el número de nuevo,
            # doble clic en Guardar), lo que infla el kg consumido y deja el
            # lote repetido como 2 filas en "Lotes de MP consumidos" del
            # reporte. Si de verdad hay más kg que sumarle a un lote que ya
            # está en esta corrida, se hace editando esa fila (✎ en
            # "Últimas asignaciones"), no creando otra.
            ya_existe = conn.execute(
                text(
                    "SELECT kg_asignados, turno FROM asignaciones "
                    "WHERE lote_numero = :n AND corrida_id = :c"
                ),
                {"n": a.lote_numero, "c": a.corrida_id},
            ).mappings().first()
            if ya_existe is not None:
                kg_txt = f"{float(ya_existe['kg_asignados']):,.2f} kg" if ya_existe["kg_asignados"] is not None else "kg pendiente"
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"El lote {a.lote_numero} ya está registrado en esta corrida "
                        f"({kg_txt}, turno {ya_existe['turno']}) - para agregar más kg, "
                        'edítelo en «Últimas asignaciones» (✎) en vez de crear otro registro.'
                    ),
                )
            if a.tipo_almacen_origen == "BINES" and a.bines_consumidos:
                totales, disponibles = bines_disponibles(conn, a.lote_numero)
                if disponibles is not None and a.bines_consumidos > disponibles:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Ese lote solo tiene {disponibles} bin(es) disponibles (de {totales} en total).",
                    )
            kg_final, kg_ajustado = _ajustar_kg_a_saldo(conn, a.lote_numero, a.kg_asignados, a.bines_consumidos)
            result = conn.execute(
                text(
                    """
                    INSERT INTO asignaciones
                        (lote_numero, corrida_id, fecha_proceso, turno, tipo_almacen_origen, kg_asignados, bines_consumidos, porcentaje_descuento, observaciones)
                    VALUES
                        (:lote_numero, :corrida_id, (now() AT TIME ZONE 'America/Lima'), :turno, :origen, :kg, :bines, :desc, :obs)
                    RETURNING id
                    """
                ),
                {
                    "lote_numero": a.lote_numero,
                    "corrida_id": a.corrida_id,
                    "turno": a.turno,
                    "origen": a.tipo_almacen_origen,
                    "kg": kg_final,
                    "bines": a.bines_consumidos,
                    "desc": a.porcentaje_descuento,
                    "obs": a.observaciones,
                },
            )
            new_id = result.scalar()
            # Registrar consumo y el "estado" del lote (En proceso/En espera/
            # Procesado) eran dos cosas totalmente desconectadas - el saldo se
            # actualizaba solo, pero el estado se quedaba en lo que decía la
            # última sincronización de Trazabilidad (o en nada), así que un
            # lote podía llevar miles de kg ya registrados y seguir viéndose
            # "En espera", o (caso real) la hoja de
            # Google podía marcarlo "Procesado" mientras acá casi no se le
            # había registrado nada. Ahora, apenas se registra CUALQUIER
            # consumo de un lote, se marca su estado a mano - mismo campo
            # que ya se podía tocar desde Lotes, solo que ahora se dispara solo.
            _marcar_estado_por_consumo(conn, a.lote_numero)
            _sync_lote_derivado_pre_cc(conn, a.lote_numero)
        return {"id": new_id, "ok": True, **({"kg_ajustado": kg_final} if kg_ajustado else {})}
    except HTTPException:
        raise
    except Exception as e:
        # el trigger de saldo insuficiente (trg_validar_saldo_lote) llega aquí como una regla de la base,
        # ya escrita en español: _error_http la muestra tal cual; el resto de errores se traducen.
        raise _error_http(e)


class EditarAsignacion(BaseModel):
    kg_asignados: Optional[float] = None  # None = volver a dejarla en "kg pendiente"
    bines_consumidos: Optional[int] = None  # solo aplica si el lote es de bines - el front recalcula el kg a partir de esto
    porcentaje_descuento: Optional[float] = None


@app.post("/api/asignaciones/{asignacion_id}")
def editar_asignacion(asignacion_id: int, a: EditarAsignacion):
    """Corrige una asignacion ya registrada. Si el origen es BINES, el front
    manda la cantidad de bines corregida junto con el kg ya recalculado
    (bines x kg-por-bin) - no le pide a producción que calcule el kg a mano.
    Si es SILO, bines_consumidos llega en null y se guarda así (nunca tuvo
    bines). kg_asignados=None vuelve a dejar la fila en "kg pendiente" (por
    si se confirmó un kg por error y hay que deshacerlo)."""
    if a.kg_asignados is not None and a.kg_asignados <= 0:
        raise HTTPException(status_code=400, detail="El peso a asignar debe ser mayor a 0.")
    try:
        with engine.begin() as conn:
            lote_numero = conn.execute(
                text("SELECT lote_numero FROM asignaciones WHERE id = :id"), {"id": asignacion_id}
            ).scalar()
            if lote_numero is None:
                raise HTTPException(status_code=404, detail="Asignación no encontrada.")
            if a.bines_consumidos:
                totales, disponibles = bines_disponibles(conn, lote_numero, excluir_asignacion_id=asignacion_id)
                if disponibles is not None and a.bines_consumidos > disponibles:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Ese lote solo tiene {disponibles} bin(es) disponibles (de {totales} en total).",
                    )
            kg_final, kg_ajustado = _ajustar_kg_a_saldo(conn, lote_numero, a.kg_asignados, a.bines_consumidos, excluir_asignacion_id=asignacion_id)
            result = conn.execute(
                text(
                    "UPDATE asignaciones SET kg_asignados = :kg, bines_consumidos = :bines, porcentaje_descuento = :desc "
                    "WHERE id = :id RETURNING id"
                ),
                {"id": asignacion_id, "kg": kg_final, "bines": a.bines_consumidos, "desc": a.porcentaje_descuento},
            )
            if result.scalar() is None:
                raise HTTPException(status_code=404, detail="Asignación no encontrada.")
            # mismo criterio que al crear: recalcula si el lote quedó en 0
            # kg de saldo tras la corrección (Procesado) o si le sigue
            # quedando algo (En proceso) - una edición también puede ser la
            # que complete el "kg pendiente" que lo termina de golpe.
            _marcar_estado_por_consumo(conn, lote_numero)
            _sync_lote_derivado_pre_cc(conn, lote_numero)
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)
    return {"ok": True, **({"kg_ajustado": kg_final} if kg_ajustado else {})}


@app.delete("/api/asignaciones/{asignacion_id}")
def eliminar_asignacion(asignacion_id: int):
    with engine.begin() as conn:
        lote_numero = conn.execute(
            text("SELECT lote_numero FROM asignaciones WHERE id = :id"), {"id": asignacion_id}
        ).scalar()
        if lote_numero is None:
            raise HTTPException(status_code=404, detail="Asignación no encontrada.")
        conn.execute(text("DELETE FROM asignaciones WHERE id = :id"), {"id": asignacion_id})
        _marcar_estado_por_consumo(conn, lote_numero)
        _sync_lote_derivado_pre_cc(conn, lote_numero)
    return {"ok": True}


# ---------------------------------------------------------------------------
# paradas (tiempos muertos de una corrida)
# ---------------------------------------------------------------------------
_PARADA_COLS = (
    "turno, area_proceso, tipo_parada, equipo_afectado, descripcion_falla, "
    "responsable_solucion, solucion_obs, recomendacion"
)

_paradas_grupo_listo = False


def _asegurar_grupo_paradas() -> bool:
    """Una parada que afectó a varias corridas en paralelo (ej. JSA y JCC) se escribe UNA sola vez en la pantalla, pero se guarda como una
    fila por corrida (así cada corrida la ve en su registro y en su PDF), unidas por `grupo_id`: se editan, se cierran y se eliminan
    juntas. La columna se crea sola la primera vez que se usa, así no hace falta correr ningún script en cada PC."""
    global _paradas_grupo_listo
    if _paradas_grupo_listo:
        return True
    try:
        with engine.begin() as conn:
            # solo se altera la tabla si falta la columna: un ALTER TABLE pide un bloqueo exclusivo (aunque no cambie nada) y
            # puede quedar esperando detrás de otra consulta, con las demás pidiendo paradas detrás de él
            existe = conn.execute(text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'paradas' AND column_name = 'grupo_id'"
            )).scalar()
            if not existe:
                conn.execute(text("ALTER TABLE paradas ADD COLUMN IF NOT EXISTS grupo_id INTEGER"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS idx_paradas_grupo ON paradas(grupo_id) WHERE grupo_id IS NOT NULL"))
    except Exception as e:
        print(f"[paradas compartidas] no se pudo crear la columna: {e}")
        return False
    _paradas_grupo_listo = True
    return True


@app.get("/api/corridas/{corrida_id}/paradas")
def listar_paradas(corrida_id: int):
    con_grupo = _asegurar_grupo_paradas()
    extra = (
        "p.grupo_id, (SELECT string_agg(c2.nombre, ' · ' ORDER BY c2.nombre) FROM paradas p2 "
        "JOIN corridas c2 ON c2.id = p2.corrida_id WHERE p2.grupo_id = p.grupo_id AND p2.id <> p.id) AS tambien_en,"
    ) if con_grupo else ""
    with engine.connect() as conn:
        result = conn.execute(
            text(
                f"""
                SELECT p.id, p.corrida_id, p.hora_inicio, p.hora_fin, {_PARADA_COLS}, p.creado_en, {extra}
                       CASE WHEN p.hora_fin IS NULL THEN NULL
                            ELSE ROUND(EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60)
                       END AS duracion_minutos
                FROM paradas p
                WHERE p.corrida_id = :c
                ORDER BY p.hora_inicio DESC
                """
            ),
            {"c": corrida_id},
        )
        return rows(result)


class DatosParada(BaseModel):
    turno: Optional[str] = None
    hora_inicio: str
    hora_fin: Optional[str] = None
    area_proceso: Optional[str] = None
    tipo_parada: Optional[str] = None
    equipo_afectado: Optional[str] = None
    descripcion_falla: Optional[str] = None
    responsable_solucion: Optional[str] = None
    solucion_obs: Optional[str] = None
    recomendacion: Optional[str] = None
    forzar: bool = False      # la persona confirmó registrarla aunque se cruce con otra parada de la misma corrida
    solo_esta: bool = False   # al editar una parada compartida: cambiarla solo en esta corrida (la separa de las demás)


class NuevaParada(DatosParada):
    corrida_id: int
    tambien_corridas: List[int] = []     # otras corridas en paralelo a las que afectó la misma parada


def _params_parada(p: DatosParada):
    limpio = lambda s: (s.strip() or None) if isinstance(s, str) else s
    return {
        "turno": limpio(p.turno),
        "hora_inicio": p.hora_inicio,
        "hora_fin": p.hora_fin or None,
        "area_proceso": limpio(p.area_proceso),
        "tipo_parada": limpio(p.tipo_parada),
        "equipo_afectado": limpio(p.equipo_afectado),
        "descripcion_falla": limpio(p.descripcion_falla),
        "responsable_solucion": limpio(p.responsable_solucion),
        "solucion_obs": limpio(p.solucion_obs),
        "recomendacion": limpio(p.recomendacion),
    }


def _validar_horas_parada(hora_inicio, hora_fin):
    ini = _instante(hora_inicio, "hora de inicio")
    if hora_fin and _instante(hora_fin, "hora de fin") < ini:
        raise HTTPException(status_code=400, detail="La hora de fin no puede ser anterior a la hora de inicio.")


def _solape_de_parada(conn, corrida_id, hora_inicio, hora_fin, excluir_id=None):
    """Otra parada de la MISMA corrida que se cruza con esta (hora_fin vacía = sigue en curso): devuelve (inicio, fin) de la primera."""
    return conn.execute(
        text(
            """
            SELECT hora_inicio, hora_fin FROM paradas
            WHERE corrida_id = :c
              AND (CAST(:ex AS integer) IS NULL OR id <> CAST(:ex AS integer))
              AND hora_inicio < COALESCE(CAST(:fin AS timestamp), 'infinity'::timestamp)
              AND COALESCE(hora_fin, 'infinity'::timestamp) > CAST(:ini AS timestamp)
            ORDER BY hora_inicio LIMIT 1
            """
        ),
        {"c": corrida_id, "ex": excluir_id, "ini": hora_inicio, "fin": hora_fin or None},
    ).fetchone()


def _aviso_de_cruce(cruce, corrida=None) -> JSONResponse:
    donde = f"en la corrida «{corrida}»" if corrida else "en la misma corrida"
    return _pedir_confirmacion(f"Esta parada se cruza con otra ya registrada {donde} ({_hm(cruce[0])} a {_hm(cruce[1]) if cruce[1] else 'en curso'}).")


def _miembros_del_grupo(conn, parada_id: int, con_grupo: bool):
    """(id, corrida_id) de la parada y de las que comparten su grupo; solo ella si no es compartida."""
    fila = conn.execute(
        text("SELECT corrida_id, " + ("grupo_id" if con_grupo else "NULL") + " AS grupo_id FROM paradas WHERE id = :id"), {"id": parada_id}
    ).fetchone()
    if fila is None:
        return None, None, []
    if fila.grupo_id is None:
        return fila, None, [(parada_id, fila.corrida_id)]
    return fila, fila.grupo_id, [(r[0], r[1]) for r in conn.execute(text("SELECT id, corrida_id FROM paradas WHERE grupo_id = :g ORDER BY id"), {"g": fila.grupo_id})]


@app.post("/api/paradas")
def crear_parada(p: NuevaParada):
    if not p.hora_inicio:
        raise HTTPException(status_code=400, detail="La hora de inicio es obligatoria.")
    _validar_horas_parada(p.hora_inicio, p.hora_fin)
    destinos = list(dict.fromkeys([p.corrida_id] + [int(x) for x in (p.tambien_corridas or [])]))
    if len(destinos) > 1 and not _asegurar_grupo_paradas():
        raise HTTPException(status_code=500, detail="No se pudo registrar la parada en varias corridas. Intente nuevamente.")
    try:
        with engine.begin() as conn:
            nombres = {r[0]: r[1] for r in conn.execute(text("SELECT id, nombre FROM corridas WHERE id = ANY(:ids)"), {"ids": destinos})}
            faltan = [c for c in destinos if c not in nombres]
            if faltan:
                raise HTTPException(status_code=404, detail=f"La corrida {faltan[0]} no existe.")
            if not p.forzar:
                for cid in destinos:
                    cruce = _solape_de_parada(conn, cid, p.hora_inicio, p.hora_fin)
                    if cruce:
                        return _aviso_de_cruce(cruce, nombres[cid] if len(destinos) > 1 else None)
            ids = []
            for cid in destinos:
                ids.append(conn.execute(
                    text(
                        """
                        INSERT INTO paradas
                            (corrida_id, turno, hora_inicio, hora_fin, area_proceso, tipo_parada,
                             equipo_afectado, descripcion_falla, responsable_solucion, solucion_obs, recomendacion)
                        VALUES
                            (:corrida_id, :turno, :hora_inicio, :hora_fin, :area_proceso, :tipo_parada,
                             :equipo_afectado, :descripcion_falla, :responsable_solucion, :solucion_obs, :recomendacion)
                        RETURNING id
                        """
                    ),
                    {"corrida_id": cid, **_params_parada(p)},
                ).scalar())
            if len(ids) > 1:
                conn.execute(text("UPDATE paradas SET grupo_id = :g WHERE id = ANY(:ids)"), {"g": ids[0], "ids": ids})
        return {"id": ids[0], "ids": ids, "ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)


class CerrarParada(BaseModel):
    hora_fin: str


@app.post("/api/paradas/{parada_id}/cerrar")
def cerrar_parada(parada_id: int, p: CerrarParada):
    """Marca el fin de una parada que sigue en curso (hora_fin quedó en NULL
    al crearla porque todavía no se sabía cuánto iba a durar). hora_fin la
    manda el navegador (hora local de la planta) - NO se usa now() del
    servidor: hora_inicio se guarda como hora local "de pared" (viene de un
    <input datetime-local>, sin zona horaria) y un servidor en la nube suele
    correr en UTC, así que un now() del servidor quedaría ~5 horas adelantado
    frente a hora_inicio y la duración calculada saldría mal. Si la parada es
    compartida con otras corridas, se cierra en todas."""
    con_grupo = _asegurar_grupo_paradas()
    with engine.begin() as conn:
        inicio = conn.execute(text("SELECT hora_inicio FROM paradas WHERE id = :id AND hora_fin IS NULL"), {"id": parada_id}).scalar()
        if inicio is not None and _instante(p.hora_fin, "hora de fin") < inicio:
            raise HTTPException(status_code=400, detail=f"La hora de fin no puede ser anterior a la hora de inicio ({_hm(inicio)}).")
        _fila, _grupo, miembros = _miembros_del_grupo(conn, parada_id, con_grupo)
        result = conn.execute(
            text("UPDATE paradas SET hora_fin = :hora_fin WHERE id = ANY(:ids) AND hora_fin IS NULL RETURNING id"),
            {"ids": [m[0] for m in miembros] or [parada_id], "hora_fin": p.hora_fin},
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Parada no encontrada o ya estaba cerrada.")
    return {"ok": True}


@app.post("/api/paradas/{parada_id}")
def editar_parada(parada_id: int, p: DatosParada):
    """Edita una parada. Si es compartida con otras corridas en paralelo, el cambio se aplica a todas (salvo `solo_esta`)."""
    if not p.hora_inicio:
        raise HTTPException(status_code=400, detail="La hora de inicio es obligatoria.")
    _validar_horas_parada(p.hora_inicio, p.hora_fin)
    con_grupo = _asegurar_grupo_paradas()
    try:
        with engine.begin() as conn:
            fila, grupo, miembros = _miembros_del_grupo(conn, parada_id, con_grupo)
            if fila is None:
                raise HTTPException(status_code=404, detail="Parada no encontrada.")
            if p.solo_esta:
                miembros = [(parada_id, fila.corrida_id)]
            nombres = {r[0]: r[1] for r in conn.execute(text("SELECT id, nombre FROM corridas WHERE id = ANY(:ids)"), {"ids": [m[1] for m in miembros]})}
            if not p.forzar:
                for mid, cid in miembros:
                    cruce = _solape_de_parada(conn, cid, p.hora_inicio, p.hora_fin, excluir_id=mid)
                    if cruce:
                        return _aviso_de_cruce(cruce, nombres.get(cid) if len(miembros) > 1 else None)
            for mid, _cid in miembros:
                result = conn.execute(
                    text(
                        """
                        UPDATE paradas SET
                            turno = :turno, hora_inicio = :hora_inicio, hora_fin = :hora_fin,
                            area_proceso = :area_proceso, tipo_parada = :tipo_parada,
                            equipo_afectado = :equipo_afectado, descripcion_falla = :descripcion_falla,
                            responsable_solucion = :responsable_solucion, solucion_obs = :solucion_obs,
                            recomendacion = :recomendacion
                        WHERE id = :id RETURNING id
                        """
                    ),
                    {"id": mid, **_params_parada(p)},
                )
                if result.scalar() is None:
                    raise HTTPException(status_code=404, detail="Parada no encontrada.")
            if p.solo_esta and grupo is not None:                  # se separa del grupo; si queda una sola, deja de ser compartida
                conn.execute(text("UPDATE paradas SET grupo_id = NULL WHERE id = :id"), {"id": parada_id})
                restantes = [r[0] for r in conn.execute(text("SELECT id FROM paradas WHERE grupo_id = :g"), {"g": grupo})]
                if len(restantes) == 1:
                    conn.execute(text("UPDATE paradas SET grupo_id = NULL WHERE id = :id"), {"id": restantes[0]})
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)
    return {"ok": True}


@app.delete("/api/paradas/{parada_id}")
def eliminar_parada(parada_id: int):
    """Elimina la parada; si es compartida con otras corridas en paralelo, se elimina de todas."""
    con_grupo = _asegurar_grupo_paradas()
    with engine.begin() as conn:
        fila, _grupo, miembros = _miembros_del_grupo(conn, parada_id, con_grupo)
        if fila is None:
            raise HTTPException(status_code=404, detail="Parada no encontrada.")
        conn.execute(text("DELETE FROM paradas WHERE id = ANY(:ids)"), {"ids": [m[0] for m in miembros]})
    return {"ok": True}


# ---------------------------------------------------------------------------
# mediciones de tanque (Brix/Acidez real medido, no el estimado de los lotes)
# ---------------------------------------------------------------------------
_tanque_lotes_listo = False
MAX_LOTES_POR_TANQUE = 15   # una corrida puede tener 11 o más lotes en proceso; el tope solo evita marcar de más por error


def _asegurar_tanque_lotes() -> bool:
    """Los lotes que alimentaron cada tanque (uno a tres) se guardan en su propia tabla, que se crea sola la primera vez
    que se usa, así no hace falta correr ningún script en cada PC. Devuelve False si no se pudo crear."""
    global _tanque_lotes_listo
    if _tanque_lotes_listo:
        return True
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS tanque_lotes ("
                "medicion_id INTEGER NOT NULL REFERENCES mediciones_tanque(id) ON DELETE CASCADE, "
                "lote_numero INTEGER NOT NULL REFERENCES lotes(numero), "
                "PRIMARY KEY (medicion_id, lote_numero))"
            ))
    except Exception as e:
        print(f"[lotes por tanque] no se pudo crear la tabla: {e}")
        return False
    _tanque_lotes_listo = True
    return True


def _guardar_lotes_tanque(conn, medicion_id: int, lotes: List[int]):
    """Reemplaza los lotes de un tanque. Un tanque puede llevar varios lotes (cuando se mezclan), hasta MAX_LOTES_POR_TANQUE."""
    nums = list(dict.fromkeys(int(x) for x in lotes))
    if len(nums) > MAX_LOTES_POR_TANQUE:
        raise HTTPException(status_code=400, detail=f"Un tanque puede tener como máximo {MAX_LOTES_POR_TANQUE} lotes.")
    conn.execute(text("DELETE FROM tanque_lotes WHERE medicion_id = :m"), {"m": medicion_id})
    if not nums:
        return
    existentes = {r[0] for r in conn.execute(text("SELECT numero FROM lotes WHERE numero = ANY(:n)"), {"n": nums})}
    faltan = [n for n in nums if n not in existentes]
    if faltan:
        raise HTTPException(status_code=400, detail=f"El lote {faltan[0]} no existe.")
    conn.execute(
        text("INSERT INTO tanque_lotes (medicion_id, lote_numero) SELECT :m, x FROM unnest(CAST(:n AS integer[])) AS x"),
        {"m": medicion_id, "n": nums},
    )


@app.get("/api/corridas/{corrida_id}/mediciones-tanque")
def listar_mediciones_tanque(corrida_id: int):
    con_lotes = _asegurar_tanque_lotes()
    with engine.connect() as conn:
        result = conn.execute(
            text(
                """
                SELECT id, corrida_id, tanque, litros, brix_inicial, brix_final, acidez, ph, observaciones, creado_en,
                       ROUND(brix_final / acidez, 2) AS ratio
                FROM mediciones_tanque
                WHERE corrida_id = :c
                ORDER BY creado_en ASC
                """
            ),
            {"c": corrida_id},
        )
        filas = rows(result)
        por_medicion = {}
        if con_lotes and filas:
            for r in conn.execute(
                text("SELECT medicion_id, lote_numero FROM tanque_lotes WHERE medicion_id = ANY(:m) ORDER BY lote_numero"),
                {"m": [f["id"] for f in filas]},
            ):
                por_medicion.setdefault(r.medicion_id, []).append(r.lote_numero)
        for f in filas:
            f["lotes"] = por_medicion.get(f["id"], [])
        return filas


class NuevaMedicionTanque(BaseModel):
    corrida_id: int
    tanque: str
    litros: Optional[float] = None
    brix_inicial: float  # obligatorio - el equipo usa el promedio del inicial como referencia
    brix_final: float
    acidez: float
    ph: Optional[float] = None
    observaciones: Optional[str] = ""
    lotes: Optional[List[int]] = None  # lotes que alimentaron este tanque (hasta MAX_LOTES_POR_TANQUE); None = no tocar
    forzar: bool = False               # la persona confirmó registrarlo aunque ya haya un tanque con ese nombre en la corrida


def _numero_tanque(nombre):
    """Número de un tanque escrito como «TK12» o «tk 12»; None si el nombre no tiene ese formato."""
    m = re.fullmatch(r"\s*TK\s*0*(\d+)\s*", str(nombre or ""), re.IGNORECASE)
    return int(m.group(1)) if m else None


def _instante_para_tanque(numero, vecinos):
    """Hora de registro con la que un tanque olvidado queda ORDENADO por número entre los de su corrida: a mitad de camino entre
    el tanque anterior y el siguiente. `vecinos` = [(nombre del tanque, hora de registro)] de los tanques ya registrados.
    Devuelve None si no hay ningún tanque con número mayor (el tanque es el último y se registra con la hora de ahora)."""
    previo = siguiente = None
    for nombre, hora in vecinos:
        n = _numero_tanque(nombre)
        if n is None or n == numero:
            continue
        if n < numero and (previo is None or n > previo[0]):
            previo = (n, hora)
        if n > numero and (siguiente is None or n < siguiente[0]):
            siguiente = (n, hora)
    if siguiente is None:
        return None
    if previo is not None and previo[1] < siguiente[1]:
        return previo[1] + (siguiente[1] - previo[1]) / 2
    return siguiente[1] - timedelta(minutes=1)


@app.post("/api/mediciones-tanque")
def crear_medicion_tanque(m: NuevaMedicionTanque):
    tanque = m.tanque.strip()
    if not tanque:
        raise HTTPException(status_code=400, detail="Escriba qué tanque es (por ejemplo, TK1).")
    if m.brix_inicial <= 0:
        raise HTTPException(status_code=400, detail="El Brix inicial debe ser mayor a 0.")
    if m.brix_final <= 0:
        raise HTTPException(status_code=400, detail="El Brix final debe ser mayor a 0.")
    if m.acidez <= 0:
        raise HTTPException(status_code=400, detail="La acidez debe ser mayor a 0.")
    if m.lotes and not _asegurar_tanque_lotes():
        raise HTTPException(status_code=500, detail="No se pudieron guardar los lotes del tanque.")
    try:
        with engine.begin() as conn:
            if not m.forzar:
                previo = conn.execute(
                    text("SELECT litros, brix_inicial, brix_final FROM mediciones_tanque WHERE corrida_id = :c AND upper(replace(tanque, ' ', '')) = :t ORDER BY id LIMIT 1"),
                    {"c": m.corrida_id, "t": tanque.upper().replace(" ", "")},
                ).fetchone()
                if previo:
                    litros = f"{float(previo.litros):,.0f} L, " if previo.litros is not None else ""
                    return _pedir_confirmacion(f"Ya hay un {tanque.upper()} registrado en esta corrida ({litros}Brix {float(previo.brix_inicial):g} a {float(previo.brix_final):g}).")
            # un tanque que se registra tarde (p. ej. el TK12 cuando ya están el TK11 y el TK13) queda en su lugar por número
            numero = _numero_tanque(tanque)
            hora = None
            if numero is not None:
                vecinos = [(v.tanque, v.creado_en) for v in conn.execute(
                    text("SELECT tanque, creado_en FROM mediciones_tanque WHERE corrida_id = :c"), {"c": m.corrida_id}).fetchall()]
                hora = _instante_para_tanque(numero, vecinos)
            result = conn.execute(
                text(
                    """
                    INSERT INTO mediciones_tanque
                        (corrida_id, tanque, litros, brix_inicial, brix_final, acidez, ph, observaciones, creado_en)
                    VALUES
                        (:corrida_id, :tanque, :litros, :brix_inicial, :brix_final, :acidez, :ph, :obs, COALESCE(CAST(:hora AS timestamptz), now()))
                    RETURNING id
                    """
                ),
                {
                    "corrida_id": m.corrida_id,
                    "tanque": tanque,
                    "litros": m.litros,
                    "brix_inicial": m.brix_inicial,
                    "brix_final": m.brix_final,
                    "acidez": m.acidez,
                    "ph": m.ph,
                    "obs": m.observaciones,
                    "hora": hora,
                },
            )
            new_id = result.scalar()
            if m.lotes:
                _guardar_lotes_tanque(conn, new_id, m.lotes)
        return {"id": new_id, "ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)


class EditarMedicionTanque(BaseModel):
    tanque: str
    litros: Optional[float] = None
    brix_inicial: float
    brix_final: float
    acidez: float
    ph: Optional[float] = None
    observaciones: Optional[str] = ""
    lotes: Optional[List[int]] = None  # None = dejar los lotes como están; [] = quitarlos todos


@app.post("/api/mediciones-tanque/{medicion_id}")
def editar_medicion_tanque(medicion_id: int, m: EditarMedicionTanque):
    tanque = m.tanque.strip()
    if not tanque:
        raise HTTPException(status_code=400, detail="Escriba qué tanque es (por ejemplo, TK1).")
    if m.brix_inicial <= 0:
        raise HTTPException(status_code=400, detail="El Brix inicial debe ser mayor a 0.")
    if m.brix_final <= 0:
        raise HTTPException(status_code=400, detail="El Brix final debe ser mayor a 0.")
    if m.acidez <= 0:
        raise HTTPException(status_code=400, detail="La acidez debe ser mayor a 0.")
    if m.lotes is not None and not _asegurar_tanque_lotes():
        raise HTTPException(status_code=500, detail="No se pudieron guardar los lotes del tanque.")
    try:
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE mediciones_tanque
                    SET tanque = :tanque, litros = :litros, brix_inicial = :brix_inicial,
                        brix_final = :brix_final, acidez = :acidez, ph = :ph, observaciones = :obs
                    WHERE id = :id RETURNING id
                    """
                ),
                {
                    "id": medicion_id,
                    "tanque": tanque,
                    "litros": m.litros,
                    "brix_inicial": m.brix_inicial,
                    "brix_final": m.brix_final,
                    "acidez": m.acidez,
                    "ph": m.ph,
                    "obs": m.observaciones,
                },
            )
            if result.scalar() is None:
                raise HTTPException(status_code=404, detail="Medición no encontrada.")
            if m.lotes is not None:
                _guardar_lotes_tanque(conn, medicion_id, m.lotes)
    except HTTPException:
        raise
    except Exception as e:
        raise _error_http(e)
    return {"ok": True}


@app.delete("/api/mediciones-tanque/{medicion_id}")
def eliminar_medicion_tanque(medicion_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM mediciones_tanque WHERE id = :id RETURNING id"), {"id": medicion_id}
        )
        if result.scalar() is None:
            raise HTTPException(status_code=404, detail="Medición no encontrada.")
    return {"ok": True}


# ---------------------------------------------------------------------------
# exportar todo a Excel (.xlsx) - respaldo y para cuadrar contra Trazabilidad
# sin abrir la base. Una hoja por tabla, con los datos tal cual están ahora.
# ---------------------------------------------------------------------------
def _celda_xlsx(v):
    """Ajusta un valor de la DB para que Excel lo entienda bien: Decimal -> float,
    y las fechas con zona (creado_en, TIMESTAMPTZ en UTC) a hora de Perú sin zona
    (mismo criterio que los reportes PDF)."""
    if v is None:
        return None
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime) and v.tzinfo is not None:
        return v.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
    if isinstance(v, (datetime, date)):
        return v
    return v


def _hoja_xlsx(wb, nombre, result):
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    ws = wb.create_sheet(nombre[:31])  # Excel: máximo 31 chars por nombre de hoja
    cols = list(result.keys())
    ws.append(cols)
    # columnas de peso (kg) se ven sin decimales, igual que en la app y los
    # reportes PDF - criterio de la planta ("ningún kg con decimales,
    # en ningún lado"). Solo cambia el formato de vista, el valor real de la
    # celda no se toca (sigue con su precisión real, por si alguien construye
    # su propia fórmula sobre esta hoja). Brix/Acidez/Ratio/litros/tambores no
    # son "kg" y conservan sus decimales reales.
    cols_kg = {i for i, c in enumerate(cols, 1) if "kg" in c.lower()}
    n = 0
    for row in result:
        n += 1
        ws.append([_celda_xlsx(v) for v in row])
        for i in cols_kg:
            celda = ws.cell(row=n + 1, column=i)
            if isinstance(celda.value, (int, float)):
                celda.number_format = "#,##0"
    for c in ws[1]:
        c.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for i, col in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(42, max(12, len(str(col)) + 3))
    return n


@app.get("/api/export.xlsx")
def exportar_xlsx():
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    with engine.connect() as conn:
        _hoja_xlsx(wb, "Lotes", conn.execute(text(
            "SELECT * FROM v_saldo_lotes ORDER BY numero"
        )))
        _hoja_xlsx(wb, "Corridas", conn.execute(text(
            """
            SELECT v.*, c.estado, c.rendimiento, c.brix_promedio_tk
            FROM v_cuadre_corridas v JOIN corridas c ON c.id = v.id
            ORDER BY v.fecha_inicio
            """
        )))
        _hoja_xlsx(wb, "Consumos", conn.execute(text(
            """
            SELECT a.id, c.nombre AS corrida, a.lote_numero, l.proveedor,
                   a.turno, a.tipo_almacen_origen, a.bines_consumidos, a.kg_asignados,
                   a.creado_en, a.observaciones
            FROM asignaciones a
            JOIN corridas c ON c.id = a.corrida_id
            JOIN lotes l ON l.numero = a.lote_numero
            ORDER BY a.creado_en
            """
        )))
        _hoja_xlsx(wb, "Mediciones de tanque", conn.execute(text(
            """
            SELECT c.nombre AS corrida, m.tanque, m.litros, m.brix_inicial, m.brix_final,
                   m.acidez, m.ph, ROUND(m.brix_final / m.acidez, 2) AS ratio,
                   m.creado_en, m.observaciones
            FROM mediciones_tanque m
            JOIN corridas c ON c.id = m.corrida_id
            ORDER BY c.fecha_inicio, m.creado_en
            """
        )))
        _hoja_xlsx(wb, "Productos de salida", conn.execute(text(
            """
            SELECT c.nombre AS corrida, p.producto, p.tipo, p.tambores, p.peso_neto_tambor_kg,
                   p.pt_kg, p.volumen_litros, p.cuenta_como_pt, p.observaciones
            FROM corrida_productos p
            JOIN corridas c ON c.id = p.corrida_id
            ORDER BY c.fecha_inicio, p.producto
            """
        )))
        _hoja_xlsx(wb, "Paradas", conn.execute(text(
            """
            SELECT c.nombre AS corrida, p.turno, p.hora_inicio, p.hora_fin,
                   CASE WHEN p.hora_fin IS NULL THEN NULL
                        ELSE ROUND(EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60)
                   END AS min_total,
                   p.area_proceso, p.tipo_parada, p.equipo_afectado, p.descripcion_falla,
                   p.responsable_solucion, p.solucion_obs, p.recomendacion
            FROM paradas p
            JOIN corridas c ON c.id = p.corrida_id
            ORDER BY c.fecha_inicio, p.hora_inicio
            """
        )))

    buf = BytesIO()
    wb.save(buf)
    nombre = f"agromar-datos-{ahora_peru().strftime('%Y-%m-%d')}.xlsx"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{nombre}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/paradas/export.xlsx")
def exportar_paradas_periodo_xlsx(desde: str, hasta: str):
    """Excel de las paradas registradas en un rango de fechas (por defecto la
    semana, desde el botón de Paradas), con los mismos campos del formulario -
    para llevarlo o analizarlo aparte de la app. `hasta` cuenta el día completo."""
    try:
        d_desde = datetime.strptime(desde, "%Y-%m-%d").date()
        d_hasta = datetime.strptime(hasta, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas no válidas. Utilice el formato AAAA-MM-DD.")
    if d_desde > d_hasta:
        raise HTTPException(status_code=400, detail="La fecha 'desde' no puede ser posterior a 'hasta'.")
    p = {"d": d_desde, "h": d_hasta + timedelta(days=1)}

    with engine.connect() as conn:
        paradas = rows(conn.execute(text(
            """
            SELECT c.nombre AS corrida, p.turno, p.hora_inicio, p.hora_fin,
                   CASE WHEN p.hora_fin IS NULL THEN NULL
                        ELSE ROUND(EXTRACT(EPOCH FROM (p.hora_fin - p.hora_inicio)) / 60)
                   END AS min_total,
                   p.area_proceso, p.tipo_parada, p.equipo_afectado, p.descripcion_falla,
                   p.responsable_solucion, p.solucion_obs, p.recomendacion
            FROM paradas p
            JOIN corridas c ON c.id = p.corrida_id
            WHERE p.hora_inicio >= :d AND p.hora_inicio < :h
            ORDER BY p.hora_inicio
            """
        ), p))

    xlsx_bytes = generar_paradas_periodo_xlsx(d_desde, d_hasta, paradas)
    nombre = f"paradas-{d_desde:%Y%m%d}-a-{d_hasta:%Y%m%d}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{nombre}"',
            "Cache-Control": "no-store",
        },
    )


# subproductos (emulsión y aceite) - endpoints en subproductos.py
app.include_router(crear_router_subproductos(engine))

# campaña maracuyá (trazabilidad fruta -> corrida -> producto terminado -> despacho) - endpoints en maracuya.py
app.include_router(crear_router_maracuya(engine))

# campañas de cada fruta (fecha de inicio y de fin; se abren y se finalizan desde el tablero) - endpoints en campanas.py
app.include_router(crear_router_campanas(engine))

# reparto de lotes entre corridas en paralelo - endpoints en repartir.py
app.include_router(crear_router_repartir(engine, _sync_lote_derivado_pre_cc, _ordenar_corridas_del_reparto))


# ---------------------------------------------------------------------------
# front-end estático (todo en el mismo servicio - un solo link para compartir)
# ---------------------------------------------------------------------------
# style.css y app.js se referencian sin "?v=" desde las 8 páginas - cualquier
# cambio de diseño (como el de aquí, los bines en Lotes) puede quedarse
# invisible en un navegador que ya los tenía en caché, igual que pasó antes
# con los PDF de reporte. "no-cache" (no "no-store") obliga al navegador a
# preguntarle siempre al servidor si cambió (una vuelta rápida, 304 si no
# cambió) en vez de usar la copia guardada a ciegas por un rato. Declaradas
# ANTES del mount de StaticFiles para que Starlette las resuelva primero.
@app.get("/style.css")
def _css_sin_cache():
    return FileResponse(BASE_DIR / "web" / "style.css", media_type="text/css", headers={"Cache-Control": "no-cache"})


@app.get("/app.js")
def _js_sin_cache():
    return FileResponse(BASE_DIR / "web" / "app.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})


# Tablero (no Dashboards) es la página de entrada: es
# la pantalla "en vivo" que quiere que vea primero quien abra el link (ej.
# su jefe en una demo), Dashboards sigue accesible desde el menú Registro.
# Declarada ANTES del mount de StaticFiles para que Starlette la resuelva
# primero (StaticFiles con html=True serviría index.html - Dashboards - para
# "/" si esta ruta no existiera).
@app.get("/")
def _raiz():
    return RedirectResponse(url="/tablero.html")


# 404 con la marca de la app en vez del JSON crudo de FastAPI - pero solo
# para páginas (lo que ve alguien navegando); /api/* sigue devolviendo JSON
# tal cual, porque apiGet/apiPost en app.js leen el campo "detail" del JSON
# para mostrar el mensaje de error real (ej. "Este lote solo tiene X kg...").
async def _bd_sin_conexion(request: Request, exc: Exception):
    """Una consulta que no llegó a una excepción propia (no pasó por _error_http): también se responde 503 en español."""
    _log.error("Conexión con la base de datos perdida: %s", str(exc).split("\n")[0][:200])
    return JSONResponse(status_code=503, content={"detail": MENSAJE_SIN_BD}, headers=_CABECERAS_REINTENTO)


app.add_exception_handler(OperationalError, _bd_sin_conexion)
app.add_exception_handler(InterfaceError, _bd_sin_conexion)


class _ReintentoLecturas:
    """Si una LECTURA (GET) falla porque la base cortó la conexión (503 con X-Reintentable), la repite una vez antes de
    mostrarle el error a nadie: Neon cierra conexiones y el usuario no tiene por qué enterarse. Las escrituras nunca se
    repiten solas (podrían duplicarse)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            return await self.app(scope, receive, send)
        for intento in (1, 2):
            mensajes, reintentar = [], False

            async def captura(mensaje):
                nonlocal reintentar
                mensajes.append(mensaje)
                if mensaje["type"] == "http.response.start" and intento == 1 and mensaje["status"] == 503:
                    if (b"x-reintentable", b"1") in [(k.lower(), v) for k, v in mensaje.get("headers", [])]:
                        reintentar = True

            await self.app(scope, receive, captura)
            if reintentar:
                _log.warning("Lectura repetida tras perder la conexión con la base: %s", scope.get("path"))
                await asyncio.sleep(0.8)
                continue
            for mensaje in mensajes:
                await send(mensaje)
            return


app.add_middleware(_ReintentoLecturas)

# Comprime las páginas, estilos, scripts y JSON (el JSON de los dashboards o de la lista de lotes baja a una décima parte): el panel
# se abre con conexiones lentas, a veces por el enlace público. Va al final para quedar como capa más externa. NO comprime las
# peticiones con Range, las respuestas parciales, las descargas ni los binarios (ver compresion.py: comprimir un Range deja la
# página ilegible en el navegador que reanuda una descarga cortada).
app.add_middleware(GZipSoloTexto, minimum_size=1024, compresslevel=5)


@app.exception_handler(StarletteHTTPException)
async def _404_con_marca(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and not request.url.path.startswith("/api/"):
        return FileResponse(BASE_DIR / "web" / "404.html", status_code=404)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


app.mount("/", StaticFiles(directory=BASE_DIR / "web", html=True), name="web")
