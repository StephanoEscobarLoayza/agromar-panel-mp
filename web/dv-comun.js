"use strict";
// Piezas comunes de los dashboards de la campaña maracuyá: constructores de DOM, formatos, tooltip, tarjetas, paneles,
// columnas apiladas, barras horizontales y tabla ordenable. Son las mismas de la página Dashboards de naranja (index.html),
// con los tipos de proceso configurables (DV.dvConfig.tipos).
// Todo vive dentro de una función y solo se publica `window.DV`: así no choca con los nombres de ninguna página, venga de
// donde venga (al cambiar de campaña sin recargar, los scripts de dos páginas distintas conviven en el mismo documento).
// Cada página lo usa así:  const { el, tarjeta, … } = DV;
window.DV = (function () {

const dvConfig = { tipos: [], colorOtro: "var(--text-muted)" };       // la página pone sus tipos: [{id, color}]
const colorTipo = (id) => (dvConfig.tipos.find((t) => t.id === id) || { color: dvConfig.colorOtro }).color;

// ---------- constructores de DOM ----------
function el(tag, attrs, ...hijos) {
  const n = document.createElement(tag);
  poner(n, attrs);
  for (const h of hijos.flat(Infinity)) if (h !== null && h !== undefined && h !== false) n.append(h.nodeType ? h : document.createTextNode(String(h)));
  return n;
}
const NS = "http://www.w3.org/2000/svg";
function sv(tag, attrs, ...hijos) {
  const n = document.createElementNS(NS, tag);
  poner(n, attrs);
  for (const h of hijos.flat(Infinity)) if (h !== null && h !== undefined && h !== false) n.append(h.nodeType ? h : document.createTextNode(String(h)));
  return n;
}
function poner(n, attrs) {
  if (!attrs) return;
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.setAttribute("class", v);
    else if (k === "style") n.style.cssText = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
}

// ---------- formatos (misma convención del resto de la app: kg sin decimales, punto decimal) ----------
const dec = (n, d) => Number(n).toLocaleString("es-PE", { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtPct = (x, d = 1) => (x === null || x === undefined ? "—" : dec(x * 100, d) + " %");
function compacto(v) {
  if (v >= 1e6) return dec(v / 1e6, v % 1e6 === 0 ? 0 : 1) + " M";
  if (v >= 1e3) return dec(v / 1e3, v % 1e3 === 0 ? 0 : 1) + " mil";
  return dec(v, 0);
}
function fmtMin(m) {
  if (m === null || m === undefined) return "—";
  const t = Math.round(m);
  const h = Math.floor(t / 60), r = t % 60;
  if (h === 0) return `${r} min`;
  return r === 0 ? `${h} h` : `${h} h ${r} min`;
}
const MES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "set", "oct", "nov", "dic"];
const MES_LARGO = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "setiembre", "octubre", "noviembre", "diciembre"];
const DIA_SEM = ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"];
const parteIso = (iso) => iso.slice(0, 10).split("-").map(Number);
function fmtDia(iso, conAnio) {
  const [a, m, d] = parteIso(iso);
  return `${String(d).padStart(2, "0")} ${MES[m - 1]}${conAnio ? " " + a : ""}`;
}
function fmtRango(desde, hasta) {
  const [a1] = parteIso(desde), [a2] = parteIso(hasta);
  return desde === hasta ? fmtDia(desde, true) : `${fmtDia(desde, a1 !== a2)} – ${fmtDia(hasta, true)}`;
}
const aIso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const desdeIso = (iso) => { const [a, m, d] = parteIso(iso); return new Date(a, m - 1, d); };
function sumarDias(iso, n) { const d = desdeIso(iso); d.setDate(d.getDate() + n); return aIso(d); }
function tituloBloque(b, gran) {
  const [a, m, d] = parteIso(b.clave);
  if (gran === "mes") return `${MES_LARGO[m - 1]} ${a}`;
  if (gran === "semana") return b.hasta === b.clave ? fmtDia(b.clave, true) : `Semana del ${fmtDia(b.clave)} al ${fmtDia(b.hasta, true)}`;
  return `${DIA_SEM[desdeIso(b.clave).getDay()]} ${fmtDia(b.clave, true)}`;
}
function etiquetaEje(b, gran) {
  const [a, m] = parteIso(b.clave);
  return gran === "mes" ? `${MES[m - 1]} ${String(a).slice(2)}` : fmtDia(b.clave);
}

// ---------- tooltip único ----------
const tipEl = el("div", { class: "dv-tip", role: "tooltip", hidden: true, "data-pj-keep": "" });
document.body.append(tipEl);
function ubicarTip(x, y) {
  const r = tipEl.getBoundingClientRect();
  let left = x + 16, top = y + 16;
  if (left + r.width > window.innerWidth - 8) left = Math.max(8, x - r.width - 16);
  if (top + r.height > window.innerHeight - 8) top = Math.max(8, y - r.height - 16);
  tipEl.style.left = left + "px";
  tipEl.style.top = top + "px";
}
function mostrarTip(contenido, x, y) { tipEl.replaceChildren(contenido); tipEl.hidden = false; ubicarTip(x, y); }
function ocultarTip() { tipEl.hidden = true; }
function conTip(nodo, construir) {
  nodo.setAttribute("data-tip", "1");
  nodo.addEventListener("pointerenter", (e) => { if (e.pointerType !== "touch") mostrarTip(construir(), e.clientX, e.clientY); });
  nodo.addEventListener("pointermove", (e) => { if (!tipEl.hidden && e.pointerType !== "touch") ubicarTip(e.clientX, e.clientY); });
  nodo.addEventListener("pointerleave", ocultarTip);
  nodo.addEventListener("pointerdown", (e) => { if (e.pointerType === "touch") mostrarTip(construir(), e.clientX, e.clientY); });
  nodo.addEventListener("focus", () => { const r = nodo.getBoundingClientRect(); mostrarTip(construir(), r.left + r.width / 2, r.top); });
  nodo.addEventListener("blur", ocultarTip);
}
// los oyentes globales los pone cada página al abrirse (al cambiar de campaña se sueltan los de la anterior)
function iniciarTip() {
  if (!tipEl.isConnected) document.body.append(tipEl);
  document.addEventListener("pointerdown", (e) => { if (e.pointerType === "touch" && !e.target.closest("[data-tip]")) ocultarTip(); });
  window.addEventListener("scroll", ocultarTip, { passive: true });
}
function tipFila(color, nombre, valor) {
  return el("div", { class: "dv-tip-fila" },
    color ? el("span", { class: "dv-tip-clave", style: `background:${color}` }) : null,
    el("span", { class: "dv-tip-nom" }, nombre),
    el("strong", { class: "dv-tip-val" }, valor));
}

// ---------- piezas de interfaz ----------
// contra qué se compara: con 7 días es la «semana anterior»; con otra duración, los N días inmediatamente anteriores
let refCmp = "período anterior", refCmpConArticulo = "el período anterior";
function etiquetasDeComparacion(dias) {
  if (dias === 7) { refCmp = "semana anterior"; refCmpConArticulo = "la semana anterior"; }
  else if (dias === 1) { refCmp = "día anterior"; refCmpConArticulo = "el día anterior"; }
  else { refCmp = `${dias} días anteriores`; refCmpConArticulo = `los ${dias} días anteriores`; }
}
const mayuscula = (t) => t.charAt(0).toUpperCase() + t.slice(1);
function delta(act, prev, mejor, unidad, ref) {
  ref = ref || refCmpConArticulo;
  // unidad: "%" (variación relativa), "pp" (puntos porcentuales) o "pts" (diferencia absoluta con 1 decimal)
  if (act === null || act === undefined || prev === null || prev === undefined) return null;
  let cambio, texto;
  if (unidad === "%") {
    if (!prev) return act ? { clase: mejor === "bajo" ? "malo" : "neutro", texto: "Nuevo", aria: `Sin dato de comparación (${ref})` } : null;
    cambio = (act - prev) / Math.abs(prev);
    texto = dec(Math.abs(cambio) * 100, 1) + " %";
  } else if (unidad === "pp") {
    cambio = (act - prev) * 100;
    texto = dec(Math.abs(cambio), 1) + " pp";
  } else {
    cambio = act - prev;
    texto = dec(Math.abs(cambio), 2);
  }
  if (Math.abs(cambio) < 0.0005) return { clase: "neutro", texto: "Sin cambio", aria: `Sin cambio frente a ${ref}` };
  const sube = cambio > 0;
  const bueno = mejor === "alto" ? sube : mejor === "bajo" ? !sube : null;
  // una variación mínima (menos de 1 %, 0,5 pp o 0,05 puntos) es ruido: se muestra, pero sin pintarla de bueno ni de malo
  const ruido = unidad === "%" ? Math.abs(cambio) < 0.01 : unidad === "pp" ? Math.abs(cambio) < 0.5 : Math.abs(cambio) < 0.05;
  return {
    clase: bueno === null || ruido ? "neutro" : bueno ? "bueno" : "malo",
    texto: (sube ? "▲ " : "▼ ") + texto,
    aria: `${sube ? "Aumento" : "Disminución"} de ${texto} frente a ${ref}`,
  };
}
function chipDelta(d) { return d ? el("span", { class: `dv-delta ${d.clase}`, "aria-label": d.aria }, d.texto) : null; }

function sparkline(valores) {
  const v = valores.map((x) => (x === null || x === undefined ? null : Number(x)));
  const util = v.filter((x) => x !== null);
  if (util.length < 2) return null;
  const W = 150, H = 28, p = 4;
  const max = Math.max(...util), min = Math.min(...util, 0);
  const rango = max - min || 1;
  const pts = [];
  v.forEach((x, i) => { if (x !== null) pts.push([p + (i / (v.length - 1)) * (W - 2 * p), H - p - ((x - min) / rango) * (H - 2 * p)]); });
  const ult = pts[pts.length - 1];
  return sv("svg", { class: "dv-spark", viewBox: `0 0 ${W} ${H}`, width: W, height: H, "aria-hidden": "true" },
    sv("polyline", { points: pts.map((q) => q.join(",")).join(" "), fill: "none", stroke: "var(--text-muted)", "stroke-opacity": ".55", "stroke-width": "2", "stroke-linejoin": "round", "stroke-linecap": "round" }),
    sv("circle", { cx: ult[0], cy: ult[1], r: 4, fill: "var(--forest-2)", stroke: "var(--surface)", "stroke-width": 2 }));
}

function tarjeta({ etiqueta, valor, unidad, delta: dl, comparado, nota, spark }) {
  return el("div", { class: "dv-kpi" },
    el("div", { class: "dv-kpi-etq", title: etiqueta }, etiqueta),
    el("div", { class: "dv-kpi-valor" }, valor, unidad ? el("small", null, unidad) : null),
    dl ? el("div", { class: "dv-kpi-delta" }, chipDelta(dl), el("span", { class: "dv-kpi-nota", title: comparado ? mayuscula(refCmp) + ": " + comparado : null }, "vs " + refCmp)) : null,
    nota ? el("div", { class: "dv-kpi-nota" }, nota) : null,
    spark || null);
}

// Panel con título y, si tiene gráfico, un conmutador Gráfico | Tabla (todo gráfico tiene su tabla equivalente).
function panel(titulo, sub, cuerpo, acciones) {
  return el("div", { class: "panel" },
    el("div", { class: "panel-head" },
      el("div", { class: "dv-panel-titulo" }, el("h3", null, titulo), sub ? el("div", { class: "dv-sub" }, sub) : null),
      acciones || null),
    el("div", { class: "panel-body" }, cuerpo));
}
function panelConTabla(titulo, sub, dibujarGrafico, tabla, pendientes, pie) {
  const grafico = el("div");
  const vistaTabla = el("div", { hidden: true }, tablaSimple(tabla));
  let verTabla = false;
  const bG = el("button", { type: "button", "aria-pressed": "true" }, "Gráfico");
  const bT = el("button", { type: "button", "aria-pressed": "false" }, "Tabla");
  const cambiar = (t) => {
    verTabla = t;
    bG.setAttribute("aria-pressed", String(!t)); bT.setAttribute("aria-pressed", String(t));
    grafico.hidden = t; vistaTabla.hidden = !t;
    if (!t) dibujarGrafico(grafico);
  };
  bG.addEventListener("click", () => cambiar(false));
  bT.addEventListener("click", () => cambiar(true));
  pendientes.push(() => { if (!verTabla) dibujarGrafico(grafico); });
  return panel(titulo, sub, [grafico, vistaTabla, pie || null], el("div", { class: "dv-seg-btn", role: "group", "aria-label": "Vista" }, bG, bT));
}
function tablaSimple({ cols, filas }) {
  return el("div", { class: "dv-tabla-envoltura" }, el("table", { class: "dv-tabla" },
    el("thead", null, el("tr", null, cols.map((c, i) => el("th", { class: i ? "d" : "" }, c)))),
    el("tbody", null, filas.length
      ? filas.map((f) => el("tr", null, f.map((c, i) => el("td", { class: i ? "d" : "" }, c))))
      : el("tr", null, el("td", { colspan: cols.length, class: "dv-vacio" }, "Sin datos en este período.")))));
}
function leyenda(tipos, tipoActivo, alElegir) {
  return el("div", { class: "dv-leyenda", role: "group", "aria-label": "Tipos de proceso" }, tipos.map((t) => el("button", {
    type: "button", class: "dv-chip", "aria-pressed": String(t === tipoActivo), onclick: () => alElegir(t),
  }, el("span", { class: "dv-punto", style: `background:${colorTipo(t)}` }), t)));
}
const vacio = (texto) => el("div", { class: "dv-vacio" }, texto);

// ---------- escala del eje: pasos «redondos» ----------
function escalaBonita(max, n) {
  if (max <= 0) return { max: 1, vals: [0, 1] };
  const crudo = max / n, mag = Math.pow(10, Math.floor(Math.log10(crudo)));
  const paso = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => s >= crudo);
  const tope = Math.ceil(max / paso - 1e-9) * paso;
  const vals = [];
  for (let v = 0; v <= tope + paso / 1e6; v += paso) vals.push(Math.round(v * 1e6) / 1e6);
  return { max: tope, vals };
}

// ---------- columnas (apiladas si hay varias series): una columna por día, semana o mes ----------
// buckets: [{clave, hasta, total, partes:[{id, nombre, color, valor}], extra?: [[nombre, valor]...]}]
function dibujarColumnas(cont, buckets, o) {
  const W = Math.max(300, Math.round(cont.clientWidth || 600)), H = o.alto || 250;
  const m = { t: 20, r: 6, b: 30, l: 48 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const esc = escalaBonita(Math.max(...buckets.map((b) => b.total), 0), 4);
  const y = (v) => m.t + ph - (v / esc.max) * ph;
  const slot = pw / buckets.length;
  const bw = Math.min(24, Math.max(3, slot * 0.68));
  const gap = 2;
  const svg = sv("svg", { class: "dv-svg", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": o.aria });
  for (const v of esc.vals) {
    svg.append(sv("line", { class: v === 0 ? "dv-base" : "dv-grid", x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
    svg.append(sv("text", { class: "dv-eje", x: m.l - 8, y: y(v) + 4, "text-anchor": "end" }, compacto(v)));
  }
  const paso = Math.max(1, Math.ceil(64 / slot));
  buckets.forEach((b, i) => {
    if (i % paso === 0) svg.append(sv("text", { class: "dv-eje", x: m.l + slot * i + slot / 2, y: H - 10, "text-anchor": "middle" }, etiquetaEje(b, o.gran)));
  });
  let pico = -1;
  buckets.forEach((b, i) => { if (b.total > 0 && (pico < 0 || b.total > buckets[pico].total)) pico = i; });
  // cantidad sobre cada columna: completa si cabe y abreviada («82 mil») si no; se ponen primero las columnas más altas y se
  // descartan las que se encimarían con una etiqueta ya puesta (con pocas columnas salen todas; con muchas, las que caben)
  const etiquetas = new Map();
  const anchoTxt = (t) => t.length * 6.6 + 6;
  const ocupado = [];
  buckets.map((b, i) => ({ b, i })).filter((x) => x.b.total > 0).sort((a, b) => b.b.total - a.b.total).forEach(({ b, i }) => {
    const larga = fmtKg(b.total), texto = slot >= anchoTxt(larga) ? larga : compacto(b.total);
    const cx = m.l + slot * i + slot / 2, x0 = cx - anchoTxt(texto) / 2, x1 = cx + anchoTxt(texto) / 2;
    if (ocupado.some(([a, c]) => x0 < c && x1 > a)) return;
    ocupado.push([x0, x1]);
    etiquetas.set(i, texto);
  });
  buckets.forEach((b, i) => {
    const cx = m.l + slot * i + slot / 2;
    const g = sv("g", { class: "dv-col", tabindex: b.total > 0 ? "0" : null, role: "img", "aria-label": `${tituloBloque(b, o.gran)}: ${o.textoValor(b.total)}` });
    g.append(sv("rect", { class: "dv-col-fondo", x: m.l + slot * i, y: m.t, width: slot, height: ph, rx: 4 }));
    const partes = b.partes.filter((p) => p.valor > 0);
    let acum = 0;
    partes.forEach((p, k) => {
      const yTop = y(acum + p.valor), yBase = y(acum);
      const ultima = k === partes.length - 1;
      const y0 = yTop + (ultima ? 0 : gap / 2), y1 = yBase - (k === 0 ? 0 : gap / 2);
      const alto = Math.max(1, y1 - y0);
      const r = ultima ? Math.min(4, bw / 2, alto) : 0;
      const x0 = cx - bw / 2, x1 = cx + bw / 2;
      const d = r > 0
        ? `M${x0},${y0 + alto} L${x0},${y0 + r} Q${x0},${y0} ${x0 + r},${y0} L${x1 - r},${y0} Q${x1},${y0} ${x1},${y0 + r} L${x1},${y0 + alto} Z`
        : `M${x0},${y0} H${x1} V${y0 + alto} H${x0} Z`;
      const seg = sv("path", { class: "dv-seg", d, fill: p.color });
      if (o.alElegir && p.id) seg.addEventListener("click", () => o.alElegir(p.id));
      g.append(seg);
      acum += p.valor;
    });
    const texto = etiquetas.get(i);
    if (texto) g.append(sv("text", { class: i === pico ? "dv-pico" : "dv-val", x: Math.min(Math.max(cx, m.l + 14), W - m.r - 14), y: y(b.total) - 6, "text-anchor": "middle" }, texto));
    if (b.total > 0) conTip(g, () => {
      const c = el("div");
      c.append(el("div", { class: "dv-tip-tit" }, tituloBloque(b, o.gran)));
      [...partes].reverse().forEach((p) => c.append(tipFila(p.color, p.nombre, o.textoValor(p.valor))));
      if (partes.length > 1) c.append(el("div", { class: "dv-tip-total" }, tipFila(null, "Total", o.textoValor(b.total))));
      (b.extra || []).forEach(([n, v]) => c.append(tipFila(null, n, v)));
      return c;
    });
    svg.append(g);
  });
  cont.replaceChildren(svg);
}

// ---------- barras horizontales: etiqueta, barra de hasta 12 px y el valor en la punta ----------
// filas: [{id, etiqueta, sub, valor, color, texto, nota, tip: () => nodo, apagado}]
function barrasHorizontales(filas, o) {
  const max = Math.max(...filas.map((f) => f.valor), 1);
  // la barra más larga llega hasta donde empieza el espacio reservado al valor (--vw): el valor va siempre después de la punta
  return el("div", { class: "dv-hb-lista" }, filas.map((f) => {
    const frac = f.valor > 0 ? f.valor / max : 0;
    const clic = o && o.alElegir && f.id !== undefined;
    const fila = el("div", {
      class: "dv-hb" + (o && o.apilado ? " apilado" : "") + (f.apagado ? " apagado" : ""), tabindex: "0",
      role: clic ? "button" : "group", "aria-label": `${f.etiqueta}: ${f.texto}`,
      "aria-pressed": clic ? String(!!f.activo) : null,
    },
      el("div", { class: "dv-hb-etq", title: f.etiqueta },
        f.color ? el("span", { class: "dv-punto", style: `background:${f.color}` }) : null,
        el("span", { class: "t" }, f.etiqueta), f.sub ? el("small", null, f.sub) : null),
      el("div", { class: "dv-hb-pista" },
        el("div", { class: "dv-hb-barra", style: `width:calc((100% - var(--vw)) * ${frac});min-width:${frac > 0 ? 2 : 0}px;background:${f.color || (o && o.color) || "var(--forest-2)"}` }),
        el("div", { class: "dv-hb-val", style: `left:calc((100% - var(--vw)) * ${frac} + 8px)` }, f.texto, f.nota ? el("small", null, f.nota) : null)));
    if (f.tip) conTip(fila, f.tip);
    if (clic) {
      fila.addEventListener("click", () => o.alElegir(f.id));
      fila.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); o.alElegir(f.id); } });
    }
    return fila;
  }));
}

// ---------- tabla con columnas ordenables y «mostrar más» ----------
// opciones (todas opcionales; sin ellas la tabla se comporta como siempre):
//   buscar:  (fila) => texto donde se busca; activa el cuadro de búsqueda
//   totales: (filas visibles por el filtro) => una celda por columna, para la fila de totales del pie
//   marcador: texto del cuadro de búsqueda
function tablaOrdenable(cols, datos, ordenInicial, limite, opciones) {
  const op = opciones || {};
  let orden = { col: ordenInicial.col, asc: ordenInicial.asc };
  let todas = false, filtro = "";
  const sinTildes = (t) => String(t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const raiz = el("div");
  const cuerpo = el("div");
  const pintar = () => {
    const c = cols.find((x) => x.id === orden.col);
    const q = sinTildes(filtro).trim();
    const base = op.buscar && q ? datos.filter((r) => sinTildes(op.buscar(r)).includes(q)) : datos;
    const ord = [...base].sort((a, b) => {
      const va = c.valor(a), vb = c.valor(b);
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      const r = typeof va === "string" ? va.localeCompare(vb, "es") : va - vb;
      return (orden.asc ? r : -r) || b.id - a.id;
    });
    const visibles = todas ? ord : ord.slice(0, limite);
    const maxBarra = Math.max(...datos.map((x) => x.mp_kg), 1);
    const th = cols.map((x) => el("th", { class: x.der ? "d" : "", "aria-sort": x.id === orden.col ? (orden.asc ? "ascending" : "descending") : "none" },
      el("button", { type: "button", class: "dv-th-ord", onclick: () => { orden = { col: x.id, asc: x.id === orden.col ? !orden.asc : !!x.asc }; pintar(); } },
        x.etq, el("span", { class: "fl" }, x.id === orden.col ? (orden.asc ? "▲" : "▼") : ""))));
    const filas = visibles.map((r) => el("tr", null, cols.map((x) => el("td", { class: x.der ? "d" : "" }, x.celda(r, maxBarra)))));
    const tot = op.totales && ord.length ? op.totales(ord) : null;
    const pie = tot ? el("tfoot", null, el("tr", { class: "dv-fila-total" }, cols.map((x, i) => el("td", { class: x.der ? "d" : "" }, tot[i] === undefined || tot[i] === null ? "" : tot[i])))) : null;
    cuerpo.replaceChildren(...[
      ord.length || !op.buscar ? el("div", { class: "dv-tabla-envoltura" }, el("table", { class: "dv-tabla" }, el("thead", null, el("tr", null, th)), el("tbody", null, filas), pie))
        : el("div", { class: "dv-vacio" }, "Ninguna corrida coincide con la búsqueda."),
      base.length > limite ? el("div", { class: "dv-mas" }, el("button", { type: "button", class: "dv-btn", onclick: () => { todas = !todas; pintar(); } },
        todas ? "Mostrar menos" : `Mostrar las ${base.length} corridas`)) : null].filter(Boolean));   // replaceChildren(null) escribe «null» en pantalla
    if (op.alCambiar) op.alCambiar(base.length, datos.length);
  };
  if (op.buscar) {
    const caja = el("input", { type: "search", class: "dv-buscar", placeholder: op.marcador || "Buscar…", "aria-label": op.marcador || "Buscar", autocomplete: "off" });
    caja.addEventListener("input", () => { filtro = caja.value; todas = false; pintar(); });
    raiz.append(el("div", { class: "dv-buscar-fila" }, caja));
  }
  raiz.append(cuerpo);
  pintar();
  return raiz;
}

  return { dvConfig, colorTipo, el, sv, poner, dec, fmtPct, compacto, fmtMin, MES, MES_LARGO, DIA_SEM, parteIso, fmtDia, fmtRango, aIso, desdeIso, sumarDias, tituloBloque, etiquetaEje, ocultarTip, conTip, iniciarTip, tipFila, etiquetasDeComparacion, mayuscula, delta, chipDelta, sparkline, tarjeta, panel, panelConTabla, tablaSimple, leyenda, vacio, escalaBonita, dibujarColumnas, barrasHorizontales, tablaOrdenable };
})();
