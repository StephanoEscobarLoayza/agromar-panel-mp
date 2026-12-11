/* Campañas del panel.

   Una campaña = una fruta + una fecha de inicio + una fecha de fin (null mientras siga abierta). No se numeran ni dependen del
   año: la de maracuyá puede empezar en diciembre y seguir en el año siguiente. Cada corrida pertenece a la campaña en cuyas
   fechas cae, así que al abrir una campaña nueva no hay que tocar ningún dato.

   ► Las campañas se abren y se finalizan desde el tablero («Gestionar campañas») y se guardan en la base de datos; el servidor las
     entrega en /campanas-datos.js (window.CAMPANAS_DATOS). La lista DEFECTO de abajo solo se usa si el servidor no responde.
     El estado (próxima, en curso, finalizada) y el nombre salen solos de las fechas y de la fecha de hoy.
*/
window.Campanas = window.Campanas || (function () {
  "use strict";

  const DEFECTO = [
    { fruta: "naranja",  inicio: "2026-07-01", fin: null },
    { fruta: "maracuya", inicio: "2026-01-19", fin: "2026-09-11" },
    { fruta: "maracuya", inicio: "2026-12-14", fin: null },
  ];
  const normal = (c) => ({ id: c.id || null, fruta: c.fruta, inicio: String(c.inicio).slice(0, 10), fin: c.fin ? String(c.fin).slice(0, 10) : null });
  const LISTA = (Array.isArray(window.CAMPANAS_DATOS) ? window.CAMPANAS_DATOS : DEFECTO).map(normal);

  /** Reemplaza la lista (la misma que ven todas las funciones) por la que llega del servidor. */
  function cargar(nueva) { LISTA.splice(0, LISTA.length, ...nueva.map(normal)); }

  /** Pide al servidor la lista al día; devuelve true si cambió algo. Si no responde, se queda con la que tiene. */
  async function refrescar() {
    try {
      const r = await fetch("/api/campanas", { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!r.ok) return false;
      const antes = JSON.stringify(LISTA);
      cargar((await r.json()).campanas);
      return JSON.stringify(LISTA) !== antes;
    } catch (e) { return false; }
  }

  const MES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "set", "oct", "nov", "dic"];
  const DIA = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
  const pad = (n) => String(n).padStart(2, "0");
  const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
  const partes = (iso) => String(iso).slice(0, 10).split("-").map(Number);

  /** Hoy, como AAAA-MM-DD en la hora de esta computadora. */
  function hoy() { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }

  /** Las campañas de una fruta, de la más antigua a la más nueva. */
  const delaFruta = (fruta) => LISTA.filter((c) => c.fruta === fruta).sort((a, b) => a.inicio.localeCompare(b.inicio));

  /** «proxima» (aún no empieza), «en_curso» o «finalizada». */
  function estado(c, h) {
    h = h || hoy();
    if (c.inicio > h) return "proxima";
    return !c.fin || c.fin >= h ? "en_curso" : "finalizada";
  }

  /** «lun 14 dic» (con el día de la semana). */
  function fechaCorta(iso) {
    const [a, m, d] = partes(iso);
    return `${DIA[new Date(a, m - 1, d).getDay()]} ${d} ${MES[m - 1]}`;
  }

  /** Nombre de la campaña a partir de sus fechas: «Ene – Sep 2026», «Dic 2026 – Mar 2027» o, si sigue abierta, «Desde dic 2026». */
  function etiqueta(c) {
    const [a, m] = partes(c.inicio);
    if (!c.fin) return `Desde ${MES[m - 1]} ${a}`;
    const [a2, m2] = partes(c.fin);
    if (a === a2) return m === m2 ? `${cap(MES[m - 1])} ${a}` : `${cap(MES[m - 1])} – ${cap(MES[m2 - 1])} ${a}`;
    return `${cap(MES[m - 1])} ${a} – ${cap(MES[m2 - 1])} ${a2}`;
  }

  /** Frase corta con el estado: «en curso», «termina hoy», «finalizada el 11 sep» o «abre lun 14 dic». */
  function textoEstado(c, h) {
    const e = estado(c, h);
    if (e === "proxima") return `abre ${fechaCorta(c.inicio)}`;
    if (e === "en_curso") return !c.fin ? "en curso" : c.fin === (h || hoy()) ? "termina hoy" : `termina el ${fechaCorta(c.fin)}`;
    return `finalizada el ${partes(c.fin)[2]} ${MES[partes(c.fin)[1] - 1]}`;
  }

  /** La campaña que corresponde mostrar de una fruta: la que está en curso; si no hay, la próxima; si no, la última finalizada. */
  function vigente(fruta, h) {
    const l = delaFruta(fruta);
    return [...l].reverse().find((c) => estado(c, h) === "en_curso") || l.find((c) => estado(c, h) === "proxima") || l[l.length - 1] || null;
  }

  /** Todas las campañas que ya terminaron (de todas las frutas), las más recientes primero. */
  const finalizadas = (h) => LISTA.filter((c) => estado(c, h) === "finalizada").sort((a, b) => b.fin.localeCompare(a.fin));

  // La campaña que se está mirando se recuerda solo durante el día en que se eligió: al día siguiente se vuelve a la vigente,
  // para que nadie siga viendo una campaña vieja sin darse cuenta cuando ya empezó otra.
  const clave = (fruta) => `campana:${fruta}`;
  function elegir(fruta, inicio) {
    try { localStorage.setItem(clave(fruta), JSON.stringify({ inicio, dia: hoy() })); } catch (e) { /* sin almacenamiento: se usa la vigente */ }
  }
  function elegida(fruta) {
    try {
      const g = JSON.parse(localStorage.getItem(clave(fruta)) || "null");
      const c = g && g.dia === hoy() ? delaFruta(fruta).find((x) => x.inicio === g.inicio) : null;
      if (c) return c;
    } catch (e) { /* valor dañado: se ignora */ }
    return vigente(fruta);
  }

  /** Parámetros para pedirle al servidor solo los datos de la campaña elegida: «camp_desde=…&camp_hasta=…». */
  function consulta(fruta) {
    const c = elegida(fruta);
    if (!c) return "";
    return `camp_desde=${c.inicio}` + (c.fin ? `&camp_hasta=${c.fin}` : "");
  }

  /** De qué fecha a qué fecha va la campaña hasta hoy (para «Toda la campaña»). */
  function rango(c) {
    const h = hoy();
    return { desde: c.inicio, hasta: c.fin && c.fin < h ? c.fin : (h < c.inicio ? c.inicio : h) };
  }

  /** Pone en la página el nombre de la campaña elegida (encabezado y pie) y un selector para cambiarla. */
  function rotular(fruta, nombreFruta) {
    const c = elegida(fruta);
    if (!c) return;
    const eb = document.querySelector(".hero-eyebrow");
    const pie = document.querySelector(".foot-year");
    if (pie) pie.textContent = `Campaña ${nombreFruta} · ${etiqueta(c)}`;
    if (!eb || document.getElementById("campElegida")) return;
    const lista = [...delaFruta(fruta)].reverse();
    const caja = document.createElement("div");
    caja.className = "camp-actual";
    caja.id = "campElegida";
    const etq = document.createElement("label");
    etq.htmlFor = "campSelect";
    etq.textContent = "Campaña";
    const sel = document.createElement("select");
    sel.id = "campSelect";
    for (const x of lista) {
      const o = document.createElement("option");
      o.value = x.inicio;
      o.textContent = `${etiqueta(x)} · ${textoEstado(x)}`;
      o.selected = x.inicio === c.inicio;
      sel.appendChild(o);
    }
    sel.addEventListener("change", () => { elegir(fruta, sel.value); location.reload(); });
    caja.append(etq, sel);
    if (estado(c) !== "en_curso") {
      const aviso = document.createElement("span");
      aviso.className = "camp-aviso";
      aviso.textContent = estado(c) === "proxima" ? `Todavía no empieza (${fechaCorta(c.inicio)})` : "Campaña finalizada: solo consulta y correcciones";
      caja.appendChild(aviso);
    }
    eb.after(caja);
  }

  return { LISTA, hoy, delaFruta, estado, etiqueta, textoEstado, fechaCorta, vigente, finalizadas, elegir, elegida, consulta, rango, rotular, cargar, refrescar };
})();
