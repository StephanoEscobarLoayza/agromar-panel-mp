// Helpers compartidos por las 3 páginas.

// Reemplazo de confirm() nativo: en algunos navegadores (sobre todo tablet)
// el diálogo nativo es fácil de pasar por alto o no se ve bien, y parece que
// el botón "no hizo nada". Este es propio de la app, siempre visible igual
// en cualquier dispositivo. Uso: if (!(await confirmar("¿Seguro?"))) return;
function confirmar(mensaje) {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:999;display:flex;align-items:center;justify-content:center;padding:20px";
    overlay.innerHTML = `
      <div class="panel" style="max-width:420px;width:100%;margin:0">
        <div class="form-body">
          <p style="margin:0 0 18px;color:var(--text);font-size:14.5px;line-height:1.45">${escapeHtml(mensaje)}</p>
          <div style="display:flex;gap:10px;justify-content:flex-end">
            <button type="button" class="btn-link" data-accion="cancelar" style="padding:9px 16px">Cancelar</button>
            <button type="button" class="btn" data-accion="confirmar" style="width:auto;padding:9px 20px">Confirmar</button>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);
    const cerrar = (valor) => { overlay.remove(); resolve(valor); };
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) cerrar(false);
      const btn = ev.target.closest("button[data-accion]");
      if (btn) cerrar(btn.dataset.accion === "confirmar");
    });
  });
}

// Aviso que no bloquea la pantalla (reemplaza a alert()): aparece abajo, se cierra solo y también al tocarlo.
// Uso: avisar("Elija una corrida.") o avisar("Guardado.", "ok").
function avisar(mensaje, tipo) {
  let caja = document.getElementById("avisosGlobales");
  if (!caja) {
    caja = document.createElement("div");
    caja.id = "avisosGlobales";
    caja.setAttribute("aria-live", "assertive");
    document.body.appendChild(caja);
  }
  const el = document.createElement("div");
  el.className = "aviso-global" + (tipo === "ok" ? " ok" : "");
  el.setAttribute("role", "alert");
  el.textContent = String(mensaje);
  el.addEventListener("click", () => el.remove());
  caja.appendChild(el);
  setTimeout(() => el.remove(), Math.max(5000, String(mensaje).length * 70));
}

// Si la sesión expiró (o nunca se entró), el backend responde 401 - se manda
// al login sin dejar que la página siga intentando con datos a medias.
function _siNoAutenticado(res) {
  if (res.status === 401) {
    location.href = "/login.html?next=" + encodeURIComponent(location.pathname);
    return new Promise(() => {});  // nunca resuelve: corta la cadena
  }
  return null;
}

// El servidor responde `detail` como texto, o como una lista de objetos cuando rechaza los datos enviados (antes se veía «[object Object]»).
function _mensajeError(body, res) {
  const d = body && body.detail;
  if (Array.isArray(d)) return d.map((x) => (x && x.msg) || JSON.stringify(x)).join(" ");
  return d || `Error ${res.status}`;
}

// ---------- conexión con el servidor ----------
// Mensajes claros en español cuando falla la red (antes salía «Failed to fetch»), tiempo máximo de espera, reintento
// automático de las LECTURAS y protección contra el doble envío de las escrituras. Una escritura nunca se repite sola:
// podría quedar duplicada si la respuesta se perdió pero el dato sí llegó.
class ErrorApi extends Error {
  constructor(mensaje, { estado = 0, sinConexion = false, confirmable = false } = {}) {
    super(mensaje);
    this.name = "ErrorApi";
    this.estado = estado;
    this.sinConexion = sinConexion;     // el navegador no pudo hablar con el servidor
    this.confirmable = confirmable;     // el servidor pide confirmar («parece repetido», «se cruza con otra»)
  }
}
const MSG_SIN_CONEXION = "No hay conexión con el servidor. Revise su internet: lo que escribió sigue en pantalla; vuelva a intentarlo cuando regrese la conexión.";
const MSG_LENTO = "El servidor tardó demasiado en responder. Espere unos segundos y vuelva a intentarlo; antes de repetir, revise si el registro ya se guardó.";
const MSG_NO_DISPONIBLE = "El servidor no está disponible por un momento. Intente de nuevo en unos segundos.";
const PLAZO_MS = 30000;

const _espera = (ms) => new Promise((r) => setTimeout(r, ms));

let _ultimoAvisoLento = 0;
async function _fetch(path, opciones = {}, reintentos = 0) {
  for (let intento = 0; ; intento++) {
    const control = new AbortController();
    const temporizador = setTimeout(() => control.abort(), PLAZO_MS);
    // si una lectura tarda más de 7 s se avisa (una vez por minuto): casi siempre es la conexión hacia la base de datos, no la página
    const lento = !opciones.method || opciones.method === "GET" ? setTimeout(() => {
      if (Date.now() - _ultimoAvisoLento > 60000) { _ultimoAvisoLento = Date.now(); avisar("La conexión está lenta; los datos siguen cargando…"); }
    }, 7000) : null;
    try {
      const res = await fetch(path, { ...opciones, signal: control.signal });
      clearTimeout(temporizador); clearTimeout(lento);
      if ([502, 503, 504].includes(res.status) && intento < reintentos) { await _espera(900 * (intento + 1)); continue; }
      _servidorRespondio(true);
      return res;
    } catch (e) {
      clearTimeout(temporizador); clearTimeout(lento);
      if (intento < reintentos) { await _espera(900 * (intento + 1)); continue; }
      const lento = !!(e && e.name === "AbortError");
      if (!lento) _servidorRespondio(false);
      throw new ErrorApi(lento ? MSG_LENTO : MSG_SIN_CONEXION, { sinConexion: !lento });
    }
  }
}

async function _leer(res, tolerante) {
  if (!res.ok) {
    const corte = _siNoAutenticado(res);
    if (corte) return corte;
  }
  if (res.ok && !tolerante) return res.json();
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const sinDetalle = !(body && body.detail);
    const mensaje = sinDetalle && [502, 503, 504].includes(res.status) ? MSG_NO_DISPONIBLE : _mensajeError(body, res);
    throw new ErrorApi(mensaje, { estado: res.status, confirmable: !!(body && body.requiere_confirmacion) });
  }
  return body;
}

// Un envío idéntico mientras el primero sigue en camino (o terminó hace un instante) no se manda otra vez: es el doble clic.
const _enVuelo = new Map();
const _recientes = new Map();
function _unico(clave, enviar) {
  const ahora = Date.now();
  for (const [k, v] of _recientes) if (ahora - v.cuando > 5000) _recientes.delete(k);
  const reciente = _recientes.get(clave);
  if (reciente && ahora - reciente.cuando < 1200) return Promise.resolve(reciente.resultado);
  if (_enVuelo.has(clave)) return _enVuelo.get(clave);
  const promesa = enviar()
    .then((r) => { _recientes.set(clave, { cuando: Date.now(), resultado: r }); return r; })
    .finally(() => _enVuelo.delete(clave));
  _enVuelo.set(clave, promesa);
  return promesa;
}

async function apiGet(path) {
  return _leer(await _fetch(path, {}, 2));
}

function apiPost(path, data) {
  return _unico("POST " + path + " " + JSON.stringify(data), async () =>
    _leer(await _fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }), true));
}

function apiDelete(path) {
  return _unico("DELETE " + path, async () => _leer(await _fetch(path, { method: "DELETE" }), true));
}

// Guarda y, si el servidor avisa de un posible repetido o cruce («requiere confirmación»), pregunta antes de insistir.
// Devuelve null si la persona decide no registrarlo; en ese caso no hay que limpiar el formulario.
async function apiPostConfirmando(path, data) {
  try {
    return await apiPost(path, data);
  } catch (e) {
    if (e instanceof ErrorApi && e.confirmable) {
      if (await confirmar(e.message + " ¿Desea registrarlo de todos modos?")) return apiPost(path, { ...data, forzar: true });
      return null;
    }
    throw e;
  }
}

// ---------- aviso permanente cuando se pierde la conexión ----------
let _barraConexion = null;
let _vigilaConexion = null;
function _mostrarBarraConexion(texto) {
  if (!_barraConexion) {
    _barraConexion = document.createElement("div");
    _barraConexion.id = "barraSinConexion";
    _barraConexion.setAttribute("role", "status");
    _barraConexion.setAttribute("aria-live", "polite");
    document.body.appendChild(_barraConexion);
    // mientras el aviso está, se revisa cada pocos segundos si el servidor ya volvió
    const vigilar = () => setInterval(() => {
      fetch("/api/sesion", { cache: "no-store" }).then(() => _servidorRespondio(true)).catch(() => {});
    }, 6000);
    _vigilaConexion = window.__sinAnotarIntervalo ? window.__sinAnotarIntervalo(vigilar) : vigilar();   // no es de la página: sobrevive al cambio de campaña
  }
  _barraConexion.textContent = texto;
}
function _servidorRespondio(ok) {
  if (!ok) { _mostrarBarraConexion("No se puede contactar con el servidor. Lo que escribió se conserva; vuelva a intentar cuando regrese la conexión."); return; }
  if (_barraConexion) {
    _barraConexion.remove();
    _barraConexion = null;
    clearInterval(_vigilaConexion);
    avisar("Conexión restablecida.", "ok");
  }
}
window.addEventListener("offline", () => _mostrarBarraConexion("Sin conexión a internet. Lo que escribió se conserva; no se guardará nada hasta que regrese la conexión."));
window.addEventListener("online", () => { fetch("/api/sesion", { cache: "no-store" }).then(() => _servidorRespondio(true)).catch(() => {}); });
document.addEventListener("DOMContentLoaded", () => { if (!navigator.onLine) _mostrarBarraConexion("Sin conexión a internet. Lo que escribió se conserva; no se guardará nada hasta que regrese la conexión."); });

// "Cerrar sesión" en el pie de cada página - solo aparece si el login está activo.
document.addEventListener("DOMContentLoaded", () => {
  fetch("/api/sesion").then(r => r.json()).then(s => {
    if (!s || !s.auth) return;
    const foot = document.querySelector(".foot");
    if (!foot) return;
    const link = document.createElement("button");
    link.type = "button";
    link.className = "btn-link";
    link.textContent = "Cerrar sesión";
    link.style.cssText = "margin-top:14px;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--text-muted)";
    link.addEventListener("click", async () => {
      await fetch("/api/logout", { method: "POST" }).catch(() => {});
      location.href = "/login.html";
    });
    foot.appendChild(link);
  }).catch(() => {});
});

function fmtKg(n) {
  // Criterio de la planta: ningun kg se muestra con decimales, nunca
  // (antes solo se redondeaba el "saldo"; ahora aplica en TODA
  // la app). Redondea solo la VISTA, el numero real en la base no se toca.
  if (n === null || n === undefined) return "—";
  return Math.round(Number(n)).toLocaleString("es-PE");
}

// alias - el saldo usa la misma regla que cualquier otro kg ahora.
const fmtSaldo = fmtKg;

// Si un numero de KPI no entra en su tarjeta (ej. el total de MP de toda la
// campaña, que va creciendo), el navegador lo cortaba o lo partia en
// cualquier lado (a veces justo despues de un solo digito - se ve peor que
// simplemente achicar la letra). Se llama despues de pintar cada tanda de
// tarjetas KPI - achica el font-size del numero hasta que quepa en una
// sola linea, nunca lo envuelve.
function ajustarKpiValues(root) {
  (root || document).querySelectorAll(".kpi-value").forEach(el => {
    el.style.fontSize = "";
    let size = parseFloat(getComputedStyle(el).fontSize);
    while (el.scrollWidth > el.clientWidth + 1 && size > 13) {
      size -= 1;
      el.style.fontSize = size + "px";
    }
  });
}

function fmtInt(n) {
  if (n === null || n === undefined) return "—";
  return Number(n).toLocaleString("es-PE");
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleDateString("es-PE", { day: "2-digit", month: "short" }) + " " +
         d.toLocaleTimeString("es-PE", { hour: "2-digit", minute: "2-digit" });
}

const MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "set", "oct", "nov", "dic"];

function fmtFechaSola(iso) {
  // Para columnas DATE puras (fecha_ingreso de un lote, sin hora) - nunca
  // pasarlas por fmtDate()/new Date() a secas: un string "2026-09-08" sin
  // hora se interpreta como medianoche UTC, y en Perú (UTC-5) se muestra
  // como el día ANTERIOR a las 7pm (mismo problema ya documentado con
  // TIMESTAMP vs hora local, pero al revés: acá no hay hora que mezclar,
  // el problema es que JS igual le inventa una). Se parsean los números
  // directo, sin darle a JS la oportunidad de reinterpretar la zona horaria.
  if (!iso) return "—";
  const [anio, mes, dia] = iso.split("-").map(Number);
  return `${String(dia).padStart(2, "0")}-${MESES_CORTOS[mes - 1]}`;
}

// Un lote derivado (número negativo) es, por defecto, producto de una corrida PRE CC. Si su proveedor empieza por
// "REPROCESO", es jugo (p. ej. cilindros observados) que se vuelve a procesar: se rotula REPROCESO.
function etiquetaDerivado(proveedor) {
  return /^\s*reproceso/i.test(proveedor || "") ? "REPROCESO" : "PRE CC";
}

function escapeHtml(s) {
  const div = document.createElement("div");
  div.textContent = s ?? "";
  return div.innerHTML;
}

// Hora local "de pared" en formato para <input type="datetime-local"> -
// úsala siempre que el backend necesite "la hora de ahora": el servidor
// puede correr en UTC pero las columnas de fecha de esta app son TIMESTAMP
// sin zona, guardadas como hora local de Perú tal cual la escribe el
// navegador. Si el servidor pusiera su propio now() en vez de esto, quedaría
// ~5 horas adelantado frente a cualquier otra hora de la misma fila puesta
// por el usuario (así se detectó el desfase en las paradas).
function ahoraLocal() {
  const d = new Date();
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
}

// ---------- menús desplegables del nav (Registro / Calidad, y los que se
// agreguen después) - un botón .nav-dropdown-btn[data-menu="idDelMenu"] abre
// el <div class="nav-dropdown-menu" id="idDelMenu"> correspondiente, que vive
// al final del <body> (fuera del hero, que tiene overflow:hidden) y se
// posiciona con position:fixed según el botón que lo abrió ----------
document.addEventListener("DOMContentLoaded", () => {
  const botones = document.querySelectorAll(".nav-dropdown-btn[data-menu]");
  if (botones.length === 0) return;

  function cerrarTodos() {
    document.querySelectorAll(".nav-dropdown-menu").forEach((m) => { m.hidden = true; });
  }

  botones.forEach((btn) => {
    const menu = document.getElementById(btn.dataset.menu);
    if (!menu) return;
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const abrir = menu.hidden;
      cerrarTodos();
      if (abrir) {
        const r = btn.getBoundingClientRect();
        menu.style.left = Math.round(r.left) + "px";
        menu.style.top = Math.round(r.bottom + 6) + "px";
        menu.hidden = false;
        // en el celular el botón de la columna derecha dejaba el menú fuera de la pantalla: se acota al ancho visible
        const maxIzq = document.documentElement.clientWidth - menu.getBoundingClientRect().width - 8;
        menu.style.left = Math.max(8, Math.min(Math.round(r.left), maxIzq)) + "px";
      }
    });
  });

  document.addEventListener("click", (ev) => {
    document.querySelectorAll(".nav-dropdown-menu").forEach((menu) => {
      const btn = document.querySelector(`[data-menu="${menu.id}"]`);
      if (!menu.hidden && !menu.contains(ev.target) && ev.target !== btn && btn && !btn.contains(ev.target)) {
        menu.hidden = true;
      }
    });
  });
  document.addEventListener("scroll", cerrarTodos, true);
  window.addEventListener("resize", cerrarTodos);
});

// ---------- tablas anchas (Lotes, Registrar, etc.): la rueda del mouse las
// mueve de lado a lado mientras el cursor está encima, en vez de tener que
// bajar hasta el final de una tabla larga para encontrar la barra de scroll
// horizontal - en una PC sin trackpad no hay gesto de swipe lateral, era la
// única forma de moverse. Si el gesto ya es horizontal
// (trackpad/mouse con rueda lateral) se deja pasar tal cual. ----------
document.addEventListener("wheel", (ev) => {
  const wrap = ev.target.closest(".table-wrap");
  if (!wrap || wrap.scrollWidth <= wrap.clientWidth) return;
  if (Math.abs(ev.deltaY) <= Math.abs(ev.deltaX)) return;
  wrap.scrollLeft += ev.deltaY;
  ev.preventDefault();
}, { passive: false });

// Tablas anchas en el celular: cada celda lleva el nombre de su columna (se muestra al verse como tarjeta)
// y las tablas que se desbordan se marcan para avisar que se pueden deslizar hacia un lado.
(function () {
  function rotular(tabla) {
    const etiquetas = [...tabla.querySelectorAll("thead th")].map((th) => th.textContent.trim());
    tabla.querySelectorAll("tbody tr, tfoot tr").forEach((tr) => {
      let col = 0;
      [...tr.children].forEach((td) => {
        if (td.dataset.label === undefined) td.dataset.label = etiquetas[col] || "";
        col += td.colSpan || 1;
      });
    });
  }
  function marcarDesborde() {
    document.querySelectorAll(".table-wrap").forEach((w) => {
      w.classList.toggle("desborda", w.clientWidth > 0 && w.scrollWidth > w.clientWidth + 4);
    });
  }
  const vistas = new WeakSet();
  let pendiente = null;
  function revisar() {
    document.querySelectorAll("table.tabla-tarjetas").forEach((t) => {
      rotular(t);
      if (!vistas.has(t)) { vistas.add(t); new MutationObserver(() => rotular(t)).observe(t, { childList: true, subtree: true }); }
    });
    marcarDesborde();
  }
  function programar() { clearTimeout(pendiente); pendiente = setTimeout(revisar, 150); }
  let observando = false;
  document.addEventListener("DOMContentLoaded", () => {
    revisar();
    if (!observando) { observando = true; new MutationObserver(programar).observe(document.body, { childList: true, subtree: true }); }
    window.addEventListener("resize", programar);
  });
})();

// ---------- cambio de campaña (lista de campañas) ----------
// El selector del encabezado es un botón con la campaña actual: al tocarlo se abre la lista de TODAS las campañas (naranja,
// maracuyá y las que vienen) para pasar de una a otra sin volver al tablero. Al elegir una NO se recarga la página: se pide en
// segundo plano la página equivalente de la otra campaña (Dashboards ↔ Dashboards, Corridas ↔ Corridas…), se cambian el
// encabezado y el contenido en el mismo lugar y se corren sus scripts como si la página acabara de abrirse. Los menús, la
// sesión, los estilos y las tipografías ya están cargados, así que solo viaja la página nueva (y sus datos). Si algo falla, o
// la página destino usa atributos onclick=…, se navega de forma normal.
(function () {
  "use strict";
  const MAR = "maracuya", NAR = "naranja";
  const A_MARACUYA = {
    "": "maracuya.html", "tablero.html": "maracuya.html", "index.html": "maracuya.html",
    "corridas.html": "maracuya-corridas.html", "registrar.html": "maracuya-registrar.html", "repartir.html": "maracuya-corridas.html",
    "lotes.html": "maracuya-lotes.html", "trazabilidad.html": "maracuya-trazabilidad.html", "sincronizar.html": "maracuya-sincronizar.html", "paradas.html": "maracuya-paradas.html", "mediciones.html": "maracuya-mediciones.html",
  };
  const A_NARANJA = {
    "maracuya.html": "index.html", "maracuya-corridas.html": "corridas.html", "maracuya-registrar.html": "registrar.html", "maracuya-lotes.html": "lotes.html",
    "maracuya-trazabilidad.html": "trazabilidad.html", "maracuya-sincronizar.html": "sincronizar.html", "maracuya-paradas.html": "paradas.html", "maracuya-mediciones.html": "mediciones.html",
  };
  const archivo = (ruta) => (ruta || location.pathname).split("/").pop();
  const enMaracuya = () => document.body.dataset.campana === MAR;
  const paginaPar = (haciaMaracuya) => "/" + ((haciaMaracuya ? A_MARACUYA : A_NARANJA)[archivo()] || (haciaMaracuya ? "maracuya.html" : "index.html"));
  const paginaActual = () => location.pathname + location.search;

  // ---- estilos del interruptor y de la entrada del contenido (se inyectan una sola vez y nunca se quitan)
  function inyectarCss() {
    if (document.getElementById("css-campana")) return;
    const estilo = document.createElement("style");
    estilo.id = "css-campana";
    estilo.setAttribute("data-keep", "");
    estilo.textContent = [
      ".camp-sel{--punto:var(--citrus);display:inline-flex;align-items:center;gap:11px;padding:7px 14px 7px 13px;border:0;border-radius:12px;background:rgba(244,239,224,.12);color:#F4EFE0;font-family:inherit;text-align:left;cursor:pointer;transition:background .15s}",
      ".camp-sel[data-on='maracuya']{--punto:#EDC531}",
      ".camp-sel:hover,.camp-sel[aria-expanded='true']{background:rgba(244,239,224,.2)}",
      ".camp-sel:focus-visible{outline:2px solid #F4EFE0;outline-offset:2px}",
      ".camp-punto{flex:none;width:12px;height:12px;border-radius:50%;background:var(--punto);box-shadow:0 0 0 3px rgba(244,239,224,.18);transition:background .3s}",
      ".camp-sel-txt{display:flex;flex-direction:column;gap:3px;line-height:1}",
      ".camp-sel-txt small{font-size:9.5px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:#CBDCD1}",
      ".camp-sel-txt b{font-size:14px;font-weight:600}",
      ".camp-sel .nav-caret{margin-left:4px;transition:transform .2s}",
      ".camp-sel[aria-expanded='true'] .nav-caret{transform:rotate(180deg)}",
      ".mark-row .camp-sel{margin-left:14px;margin-right:auto}",          // siempre pegado al logo, igual en las dos campañas
      ".camp-menu{position:fixed;z-index:210;width:min(220px,calc(100vw - 16px));max-height:calc(100vh - 100px);overflow-y:auto;background:var(--surface);border:1px solid var(--border);border-radius:14px;box-shadow:var(--shadow);padding:6px;display:flex;flex-direction:column;gap:2px;color:var(--text)}",
      ".camp-menu[hidden]{display:none}",
      ".camp-op{--c:var(--citrus);display:flex;align-items:center;gap:12px;padding:10px 12px;border-radius:9px;font-size:14px;font-weight:500;color:var(--text);text-decoration:none;font-family:inherit}",
      "a.camp-op:hover,a.camp-op:focus-visible{background:var(--surface-2);outline:none}",
      "a.camp-op.on{background:var(--camp-tint,var(--citrus-tint));font-weight:600}",
      ".camp-op .pt{flex:none;width:10px;height:10px;border-radius:50%;background:var(--c)}",
      ".camp-op .ck{flex:none;margin-left:auto;width:15px;height:15px;color:var(--text-2)}",
      ".camp-op.off{opacity:.45;cursor:default}",
      "@keyframes pj-entra{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}",
      "body.pj-entra .hero ~ .wrap{animation:pj-entra .32s ease both}",
      "@media (max-width:760px){.mark-row .camp-sel{order:3;width:100%;margin:0}}",
      "@media (prefers-reduced-motion:reduce){.camp-sel,.camp-punto,.camp-sel .nav-caret{transition:none}body.pj-entra .hero ~ .wrap{animation:none}}",
    ].join("\n");
    document.head.appendChild(estilo);
  }

  // ---- las campañas de la lista: mismo orden y colores que las tarjetas del tablero (allí además van las fotos). Solo
  //      naranja y maracuyá tienen pantallas; las demás aparecen como «Próximamente».
  const FRUTAS = [
    { slug: NAR, nombre: "Naranja", color: "var(--citrus)", pantallas: true },
    { slug: MAR, nombre: "Maracuyá", color: "#EDC531", pantallas: true },
    { slug: "fresa", nombre: "Fresa", color: "#E0404F" },
    { slug: "mango", nombre: "Mango", color: "#F2C230" },
    { slug: "kion", nombre: "Kion", color: "#C9A36A" },
    { slug: "pina", nombre: "Piña", color: "#F0C419" },
    { slug: "sandia", nombre: "Sandía", color: "#58C26A" },
    { slug: "durazno", nombre: "Durazno", color: "#F2A07A" },
  ];
  const ICONO_OK = '<svg class="ck" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7"/></svg>';

  // ---- el botón del encabezado (un solo elemento que se conserva de una página a otra) y su lista (vive en el <body>, también se conserva)
  let sel = null, menu = null;
  function ponerEtiqueta(campana) {
    const mar = campana === MAR;
    sel.dataset.on = campana;
    sel.querySelector("b").textContent = mar ? "Maracuyá" : "Naranja";
    sel.setAttribute("aria-label", `Campaña ${mar ? "Maracuyá" : "Naranja"}: cambiar de campaña`);
  }
  function actualizarInterruptor() { ponerEtiqueta(enMaracuya() ? MAR : NAR); }

  function pintarMenu() {
    const foco = menu.contains(document.activeElement) ? document.activeElement.dataset.campana : null;
    const mar = enMaracuya();
    menu.innerHTML = FRUTAS.map((f) => {
      if (!f.pantallas) return `<span class="camp-op off" role="menuitem" aria-disabled="true" aria-label="${f.nombre}, próximamente" title="Próximamente" style="--c:${f.color}"><span class="pt"></span>${f.nombre}</span>`;
      const actual = (f.slug === MAR) === mar;
      return `<a class="camp-op${actual ? " on" : ""}" role="menuitem" href="${actual ? paginaActual() : paginaPar(f.slug === MAR)}" data-campana="${f.slug}" style="--c:${f.color}"${actual ? ' aria-current="true"' : ""}>` +
        `<span class="pt"></span>${f.nombre}${actual ? ICONO_OK : ""}</a>`;
    }).join("");
    if (foco) { const a = menu.querySelector(`[data-campana="${foco}"]`); if (a) a.focus(); }
  }
  const menuAbierto = () => !!menu && !menu.hidden;
  const fuera = (ev) => { if (!menu.contains(ev.target) && !sel.contains(ev.target)) cerrarMenu(); };
  const alDesplazar = (ev) => { if (!menu.contains(ev.target)) cerrarMenu(); };
  function cerrarMenu() {
    if (!menuAbierto()) return;
    menu.hidden = true;
    sel.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", fuera, true);
    document.removeEventListener("scroll", alDesplazar, true);
    window.removeEventListener("resize", cerrarMenu);
  }
  function crearMenu() {
    const m = document.createElement("div");
    m.id = "campMenu";
    m.className = "camp-menu";
    m.hidden = true;
    m.setAttribute("role", "menu");
    m.setAttribute("aria-label", "Campañas");
    m.setAttribute("data-pj-keep", "");                  // sobrevive al cambio de página (lo demás del <body> se reemplaza)
    m.addEventListener("click", (ev) => {
      const a = ev.target.closest("a.camp-op[data-campana]");
      if (!a || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button) return;      // «Ver todas las campañas» y los clics con teclas navegan solos
      ev.preventDefault();
      elegir(a.dataset.campana);
    });
    m.addEventListener("keydown", (ev) => {
      const items = [...m.querySelectorAll("a[role=menuitem]")];
      const i = items.indexOf(document.activeElement);
      if (ev.key === "ArrowDown") { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
      else if (ev.key === "Home") { ev.preventDefault(); items[0].focus(); }
      else if (ev.key === "End") { ev.preventDefault(); items[items.length - 1].focus(); }
      else if (ev.key === "Escape") { ev.preventDefault(); cerrarMenu(); sel.focus(); }
      else if (ev.key === "Tab") cerrarMenu();
    });
    document.body.appendChild(m);
    return m;
  }
  function abrirMenu(enfocar) {
    if (!menu) menu = crearMenu();
    precargarPar();
    pintarMenu();
    menu.hidden = false;
    sel.setAttribute("aria-expanded", "true");
    const r = sel.getBoundingClientRect();
    menu.style.top = Math.round(r.bottom + 8) + "px";
    const ancho = menu.getBoundingClientRect().width;
    menu.style.left = Math.max(8, Math.min(Math.round(r.left), document.documentElement.clientWidth - ancho - 8)) + "px";
    // al ser globales, se registran sin pasar por el anotador de la página (la lista no es de ninguna página)
    _agregar.call(document, "pointerdown", fuera, true);
    _agregar.call(document, "scroll", alDesplazar, true);
    _agregar.call(window, "resize", cerrarMenu);
    if (enfocar) (menu.querySelector("a.on") || menu.querySelector("a[role=menuitem]")).focus();
  }
  function crearInterruptor() {
    const el = document.createElement("button");
    el.type = "button";
    el.className = "camp-sel";
    el.setAttribute("aria-haspopup", "menu");
    el.setAttribute("aria-expanded", "false");
    el.setAttribute("aria-controls", "campMenu");
    el.innerHTML = '<span class="camp-punto" aria-hidden="true"></span><span class="camp-sel-txt"><small>Campaña</small><b></b></span>' +
      '<svg class="nav-caret" viewBox="0 0 10 6" fill="none" aria-hidden="true"><path d="M1 1l4 4 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    el.addEventListener("click", (ev) => { if (menuAbierto()) cerrarMenu(); else abrirMenu(ev.detail === 0); });      // detail 0: se abrió con el teclado
    el.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") { ev.preventDefault(); if (!menuAbierto()) abrirMenu(true); else menu.querySelector("a.on, a[role=menuitem]").focus(); }
      else if (ev.key === "Escape") cerrarMenu();
    });
    el.addEventListener("pointerenter", precargarPar);
    el.addEventListener("focus", precargarPar);
    return el;
  }
  function montarInterruptor() {
    const fila = document.querySelector(".hero .mark-row");
    if (!fila) return;
    inyectarCss();
    if (!sel) sel = crearInterruptor();
    actualizarInterruptor();
    if (sel.parentNode !== fila) fila.insertBefore(sel, fila.children[1] || null);
  }
  document.addEventListener("DOMContentLoaded", montarInterruptor);

  // ---- páginas de la otra campaña: se piden por adelantado (al estar quieto el usuario y al acercarse al interruptor)
  const cache = new Map();      // ruta → {t, txt}
  const VIGENCIA_MS = 5 * 60 * 1000;
  async function traer(ruta) {
    const guardada = cache.get(ruta);
    if (guardada && Date.now() - guardada.t < VIGENCIA_MS) return guardada.txt;
    const ctl = new AbortController();
    const plazo = setTimeout(() => ctl.abort(), 25000);
    try {
      const res = await fetch(ruta, { credentials: "same-origin", signal: ctl.signal });
      if (!res.ok || res.redirected) return null;        // sin sesión (redirige al login) o error: que navegue el navegador
      const txt = await res.text();
      cache.set(ruta, { t: Date.now(), txt });
      return txt;
    } catch (e) { return null; } finally { clearTimeout(plazo); }
  }
  function precargarPar() {
    if (navigator.connection && navigator.connection.saveData) return;
    const ruta = paginaPar(!enMaracuya());
    if (!cache.has(ruta)) traer(ruta);
  }
  window.addEventListener("load", () => setTimeout(() => (window.requestIdleCallback || setTimeout)(precargarPar), 1500));

  // ---- lo que una página deja «colgado» (oyentes globales y temporizadores) se anota para soltarlo al cambiar de página
  const oyentes = [], intervalos = new Set();
  let anotando = false, interno = false;
  const _agregar = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (tipo, fn, op) {
    if (anotando && (this === window || this === document || this === document.body || this === document.documentElement)) oyentes.push([this, tipo, fn, op]);
    return _agregar.call(this, tipo, fn, op);
  };
  const _intervalo = window.setInterval;
  window.setInterval = function (...a) {
    const id = _intervalo.apply(window, a);
    if (anotando && !interno) intervalos.add(id);
    return id;
  };
  window.__sinAnotarIntervalo = (fn) => { interno = true; try { return fn(); } finally { interno = false; } };   // lo usa el aviso de conexión
  function soltarPagina() {
    for (const [t, tipo, fn, op] of oyentes) t.removeEventListener(tipo, fn, op);
    oyentes.length = 0;
    intervalos.forEach((id) => clearInterval(id));
    intervalos.clear();
  }

  // ---- aplicar una página en el mismo documento
  const esperarCarga = (n) => new Promise((ok) => { n.onload = n.onerror = ok; });
  async function ponerCabecera(doc) {
    document.title = doc.title;
    document.head.querySelectorAll("style:not([data-keep])").forEach((s) => s.remove());
    const yaEsta = (href) => [...document.head.querySelectorAll("link[rel='stylesheet']")].some((l) => (l.getAttribute("href") || "").split("?")[0] === href.split("?")[0]);
    const espera = [];
    doc.head.querySelectorAll("link[rel='stylesheet']").forEach((l) => {
      const href = l.getAttribute("href");
      if (!href || yaEsta(href)) return;
      const nuevo = document.createElement("link");
      nuevo.rel = "stylesheet"; nuevo.href = href;
      espera.push(esperarCarga(nuevo));
      document.head.appendChild(nuevo);
    });
    doc.head.querySelectorAll("style").forEach((s) => document.head.appendChild(document.importNode(s, true)));
    await Promise.race([Promise.all(espera), _espera(4000)]);
  }
  const scriptsCargados = new Set([...document.scripts].filter((x) => x.src).map((x) => new URL(x.src, location.href).pathname));   // lo que ya corrió no se vuelve a correr
  async function correrScripts(lista) {
    for (const s of lista) {
      if (s.src) {
        const ruta = new URL(s.src, location.href).pathname;
        if (scriptsCargados.has(ruta)) continue;
        scriptsCargados.add(ruta);
        const nuevo = document.createElement("script");
        nuevo.src = s.src;
        const listo = esperarCarga(nuevo);
        document.body.appendChild(nuevo);
        await listo;
        continue;
      }
      const codigo = s.textContent;
      const estricto = /^\s*(?:\/\/[^\n]*\n|\/\*[\s\S]*?\*\/|\s)*["']use strict["']/.test(codigo);
      const nuevo = document.createElement("script");
      // dentro de un bloque { } para que sus const/let/function no choquen con los de la página anterior
      nuevo.textContent = (estricto ? '"use strict";' : "") + "{\n" + codigo + "\n}";
      document.body.appendChild(nuevo);
      nuevo.remove();
    }
  }
  let enCurso = 0;
  let ruta_actual = location.pathname;
  async function ir(ruta, { empujar = true, animar = true } = {}) {
    cerrarMenu();
    const mia = ++enCurso;
    const txt = await traer(ruta);
    if (mia !== enCurso) return true;                  // otra petición más reciente tomó el relevo
    if (txt === null) return false;
    const doc = new DOMParser().parseFromString(txt, "text/html");
    if (doc.querySelector("[onclick],[onchange],[oninput],[onsubmit]") || !doc.body) return false;
    const scripts = [...doc.body.querySelectorAll("script")].map((s) => ({ src: s.getAttribute("src") ? new URL(s.getAttribute("src"), location.origin + ruta).href : "", textContent: s.textContent }));
    doc.body.querySelectorAll("script").forEach((s) => s.remove());

    soltarPagina();
    await ponerCabecera(doc);
    if (mia !== enCurso) return true;
    document.body.className = doc.body.className;
    for (const k of Object.keys(document.body.dataset)) delete document.body.dataset[k];
    for (const [k, v] of Object.entries(doc.body.dataset)) document.body.dataset[k] = v;
    const estiloBody = doc.body.getAttribute("style");
    if (estiloBody) document.body.setAttribute("style", estiloBody); else document.body.removeAttribute("style");
    const conservar = [...document.body.children].filter((n) => n.id === "barraSinConexion" || n.id === "avisosGlobales" || n.hasAttribute("data-pj-keep"));
    document.body.replaceChildren(...[...doc.body.childNodes].map((n) => document.adoptNode(n)), ...conservar);
    if (empujar) history.pushState({ pj: 1 }, "", ruta);
    ruta_actual = location.pathname;

    let fallo = false;
    const alError = () => { fallo = true; };
    window.addEventListener("error", alError);
    try { await correrScripts(scripts); } catch (e) { fallo = true; }
    window.removeEventListener("error", alError);
    if (fallo) { location.replace(ruta); return true; }
    document.dispatchEvent(new Event("DOMContentLoaded"));      // los bloques de app.js (menús, pie, interruptor) se arman de nuevo
    window.scrollTo(0, 0);
    if (animar) { document.body.classList.add("pj-entra"); setTimeout(() => document.body.classList.remove("pj-entra"), 400); }
    precargarPar();
    return true;
  }

  async function elegir(campana) {
    cerrarMenu();
    if ((campana === MAR) === enMaracuya()) return;
    const haciaMaracuya = campana === MAR;
    const ruta = paginaPar(haciaMaracuya);
    ponerEtiqueta(campana);                             // el nombre y el color del botón cambian ya
    document.body.classList.toggle("camp-my", haciaMaracuya);
    const hecho = await ir(ruta);
    if (!hecho) location.href = ruta;
  }

  // atrás / adelante entre páginas que se cambiaron sin recargar
  window.addEventListener("popstate", async () => {
    if (location.pathname === ruta_actual) return;       // el mismo documento (p. ej. una búsqueda con ?q=): lo maneja la propia página
    const hecho = await ir(paginaActual(), { empujar: false, animar: false });
    if (!hecho) location.reload();
  });

  anotando = true;      // de aquí en adelante, lo que registre la página se anota para poder soltarlo
})();
