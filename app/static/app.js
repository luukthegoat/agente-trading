const $ = (s) => document.querySelector(s);
let moneda = "USD";   // moneda de la cartera (la manda el servidor)
const dinero = (v) => v == null ? "–" : v.toLocaleString("es-ES", { style: "currency", currency: moneda, currencyDisplay: "narrowSymbol" });
const simbolo = () => moneda === "USD" ? "$" : "€";
const pct = (v) => v == null ? "–" : (v >= 0 ? "+" : "") + (v * 100).toFixed(2).replace(".", ",") + " %";
const signo = (v) => v == null ? "" : v >= 0 ? "pos" : "neg";
const num = (v, d = 2) => v == null ? "–" : v.toLocaleString("es-ES", { maximumFractionDigits: d });
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

let grafico, reparto, auto = false, modo = null;
let cuenta = "agente";
try { if (localStorage.getItem("cuenta") === "reglas") cuenta = "reglas"; } catch { /* sin almacenamiento */ }

const VELOCIDADES = {
  real: [["60", "Cada minuto"], ["300", "Cada 5 min"], ["900", "Cada 15 min"]],
  replay: [["0.5", "Muy rápida"], ["3", "Normal"], ["10", "Lenta"]],
};

function prepararControles(e) {
  if (modo === e.config.modo_mercado) return;
  modo = e.config.modo_mercado;
  const real = modo === "real";
  $("#velocidad").innerHTML = VELOCIDADES[real ? "real" : "replay"]
    .map(([v, t]) => `<option value="${v}">${t}</option>`).join("");
  const actual = String(e.velocidad);
  if ([...$("#velocidad").options].some((o) => o.value === actual)) $("#velocidad").value = actual;
  else $("#velocidad").insertAdjacentHTML("afterbegin", `<option value="${actual}" selected>Cada ${actual} s</option>`);
  $("#btn-paso").textContent = real ? "Comprobar ahora" : "Avanzar 1 sesión";
  $("#btn-20").hidden = real;
}

async function api(ruta, metodo = "GET") {
  const r = await fetch(ruta, { method: metodo });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

const CADA = [1, 2, 3, 5, 10, 20];

function pintarAjustes(e) {
  const a = e.ajustes, sm = $("#modelo"), sc = $("#claude-cada");
  if (document.activeElement === sm || document.activeElement === sc) return;  // no pisar lo que se está eligiendo
  const modelos = { ...a.modelos };
  if (!modelos[a.modelo]) modelos[a.modelo] = a.modelo;
  sm.innerHTML = Object.entries(modelos).map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  sm.value = a.modelo;
  const minutos = (n) => e.config.modo_mercado === "real" ? ` (~${Math.round(n * e.velocidad / 60)} min)` : "";
  const valores = CADA.includes(a.claude_cada) ? CADA : [...CADA, a.claude_cada].sort((x, y) => x - y);
  sc.innerHTML = `<option value="eventos">cuando haya novedades</option>`
    + valores.map((n) => `<option value="${n}">${n === 1 ? "cada ciclo" : `cada ${n} ciclos`}${minutos(n)}</option>`).join("");
  sc.value = a.claude_modo === "eventos" ? "eventos" : String(a.claude_cada);
  sm.disabled = sc.disabled = !e.claude_conectado;
  sm.parentElement.title = e.claude_conectado ? "Modelo que usa Claude para decidir (Haiku es el más barato)" : "Conecta Claude para elegir modelo";
}

async function guardarAjustes(datos) {
  const r = await fetch("/api/ajustes", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(datos) });
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    alert(typeof d.detail === "string" ? d.detail : "No se pudo guardar el ajuste.");
  }
  $("#modelo").blur(); $("#claude-cada").blur();
  await refrescar();
}

const NOMBRE_DECISOR = { hibrido: "Claude + reglas", claude: "Claude", reglas: "reglas" };
const conClaude = (e) => e.config.decisor === "claude" || e.config.decisor === "hibrido";

function pintarKPIs(e) {
  prepararControles(e);
  const real = e.config.modo_mercado === "real";
  const consultas = conClaude(e) ? ` · ${e.config.consultas_hoy}/${e.config.claude_max_dia} consultas hoy` : "";
  const revision = e.config.ultima_revision ? ` · plan revisado el ${e.config.ultima_revision} (cada ${e.config.rebalanceo_dias} días)` : "";
  $("#cfg").textContent = `Decisor: ${NOMBRE_DECISOR[e.config.decisor] || e.config.decisor}${revision}${e.config.modelo ? " (" + e.config.modelo + ")" : ""}${consultas} · broker: ${e.config.broker} · ${real ? "mercado real" : "histórico (pruebas)"}`;
  const est = $("#estado-mercado");
  if (real) {
    est.className = "estado " + (e.mercado_abierto ? "abierto" : "cerrado");
    est.textContent = e.mercado_abierto ? "● Mercado abierto" : "○ Mercados cerrados";
    est.title = e.ultimo_ciclo ? `Última comprobación: ${e.ultimo_ciclo}` : "";
  } else {
    est.className = "estado"; est.textContent = "Histórico"; est.title = "";
  }
  $("#k-valor").textContent = dinero(e.valor_total);
  $("#k-rent").innerHTML = `<span class="${signo(e.rentabilidad)}">${pct(e.rentabilidad)}</span> desde ${dinero(e.capital_inicial)}`;
  $("#k-efectivo").textContent = dinero(e.efectivo);
  $("#k-invertido").textContent = `Invertido: ${dinero(e.invertido)}`;
  $("#k-ref").textContent = dinero(e.referencia);
  const vs = e.referencia ? e.valor_total / e.referencia - 1 : null;
  $("#k-vsref").innerHTML = `Agente vs índice: <span class="${signo(vs)}">${pct(vs)}</span>`;
  $("#k-dd").innerHTML = `<span class="neg">${pct(e.max_drawdown)}</span>`;
  $("#k-fecha").textContent = real
    ? `Comprobado ${e.ultimo_ciclo ?? "–"} · ${e.ciclos} ciclos operando`
    : `Sesión ${e.fecha} · ciclo ${e.ciclos}`;
  const o = e.operaciones;
  $("#k-ops").textContent = o.n;
  const acierto = o.cerradas ? Math.round(o.ganadoras / o.cerradas * 100) + " % ganadoras" : "sin ventas aún";
  $("#k-com").textContent = `Comisiones ${dinero(o.comisiones)} · ${acierto}`;
  $("#avisos").innerHTML = (e.avisos || []).map((a) => `<div>⚠ ${esc(a)}</div>`).join("")
    + (e.fin_historico ? "<div>Fin del histórico: pulsa Reiniciar para volver a empezar.</div>" : "");
  const bc = $("#btn-claude");
  bc.classList.toggle("conectado", e.claude_conectado);
  bc.textContent = e.claude_conectado ? "🧠 Claude conectado" : "🧠 Conectar Claude";
  bc.title = e.claude_conectado ? "Pulsa para desconectar o cambiar la clave" : "";
  pintarAjustes(e);
  auto = e.auto;
  $("#btn-auto").textContent = auto ? "⏸ Pausar" : "▶ Piloto automático";
}

// Cuenta atrás: el servidor da los segundos que faltan y aquí se descuentan cada segundo
let atras = null;
function duracion(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), seg = s % 60;
  if (h >= 24) return `${Math.floor(h / 24)} d ${h % 24} h`;
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${m}:${String(seg).padStart(2, "0")}`;
}
function pintarCuentaAtras() {
  if (!atras) return;
  const pasado = (Date.now() - atras.recibido) / 1000;
  const e = atras.e, ca = e.cuenta_atras || {}, partes = [];
  if (e.comprobando) partes.push("⏱ <strong>Comprobando el mercado…</strong>");
  else if (e.proxima_comprobacion_seg != null)
    partes.push(`⏱ Próxima comprobación en <strong>${duracion(e.proxima_comprobacion_seg - pasado)}</strong>`);
  else partes.push("⏸ Piloto automático en pausa");
  if (ca.proxima_apertura)
    partes.push(`🔔 Abre ${esc(ca.proxima_apertura.bolsa)} en <strong>${duracion(ca.proxima_apertura.seg - pasado)}</strong> (${esc(ca.proxima_apertura.hora)}, sin contar festivos)`);
  else if (conClaude(e) && ca.claude_revision_seg != null)
    partes.push(`🧠 Claude: revisión como tarde en <strong>${duracion(ca.claude_revision_seg - pasado)}</strong>, antes si hay novedades`);
  else if (conClaude(e) && ca.claude_en_ciclos != null)
    partes.push(`🧠 Claude decide dentro de <strong>${ca.claude_en_ciclos}</strong> comprobación(es)`);
  partes.push("Las reglas revisan el plan cada dos semanas y solo operan entre medias si Claude lo pide; el stop-loss actúa en cualquier comprobación.");
  $("#cuenta-atras").innerHTML = partes.map((p) => `<span>${p}</span>`).join("");
}
setInterval(pintarCuentaAtras, 1000);

function pintarPestanas(e) {
  for (const [n, c] of Object.entries(e.carteras || {})) {
    $(`#p-${n}-valor`).textContent = dinero(c.valor);
    $(`#p-${n}-rent`).innerHTML = `<span class="${signo(c.rentabilidad)}">${pct(c.rentabilidad)}</span> · ${c.posiciones} posiciones`;
  }
  $("#p-agente-dec").textContent = { hibrido: "(Claude + reglas)", claude: "(Claude)" }[e.config.decisor] || "(reglas: Claude no conectado)";
  document.querySelectorAll(".pestana").forEach((b) => {
    b.classList.toggle("activa", b.dataset.cuenta === cuenta);
    b.setAttribute("aria-pressed", String(b.dataset.cuenta === cuenta));
  });
  $("#nota-cuenta").hidden = cuenta !== "reglas";
  $("#h-razonamiento").textContent = cuenta === "reglas" ? "Qué han hecho las reglas y por qué" : "Qué ha hecho el agente y por qué";
}

document.querySelectorAll(".pestana").forEach((b) => (b.onclick = () => {
  cuenta = b.dataset.cuenta;
  try { localStorage.setItem("cuenta", cuenta); } catch { /* sin almacenamiento */ }
  refrescar();
}));

function pintarComparacion(e) {
  const c = e.comparacion;
  if (!c) return;
  const filas = [
    [c.claude_activo ? `🧠 Agente (${NOMBRE_DECISOR[e.config.decisor] || "Claude"})` : "📐 Agente (reglas)", c.agente],
    ["📐 Solo reglas", c.reglas],
    ["📈 Comprar y mantener SPY", c.spy],
  ];
  const sharpe = (v) => v == null ? "–" : v.toFixed(2).replace(".", ",");
  $("#t-comp tbody").innerHTML = filas.map(([n, m]) => `<tr><td>${n}</td>
    <td class="${signo(m.rentabilidad)}">${pct(m.rentabilidad)}</td><td class="neg">${pct(m.max_drawdown)}</td>
    <td>${m.volatilidad == null ? "–" : pct(m.volatilidad).replace("+", "")}</td><td>${sharpe(m.sharpe)}</td>
    <td>${m.operaciones ?? "–"}</td><td>${m.comisiones == null ? "–" : dinero(m.comisiones)}</td></tr>`).join("");
  const dias = c.agente.dias;
  $("#comp-nota").textContent = (c.claude_activo
      ? (e.config.decisor === "hibrido"
        ? "Mismas reglas, mismos precios; la única diferencia es la opinión de Claude."
        : "Misma cartera de partida y mismos precios; la única diferencia es quién decide.")
      : "Sin Claude conectado, las dos carteras siguen las mismas reglas y deberían coincidir.")
    + ` Desde ${c.desde ?? "–"} (${dias} día${dias === 1 ? "" : "s"}).`
    + (dias < 5 ? " Sharpe y volatilidad aparecen con 5 días de datos; para sacar conclusiones hacen falta semanas." : "");
}

function pintarPosiciones(e) {
  $("#t-pos tbody").innerHTML = e.posiciones.length ? e.posiciones.map((p) => `
    <tr><td>${esc(p.simbolo)}</td><td>${num(p.cantidad, 4)}</td><td>${num(p.coste_medio)}</td><td>${num(p.precio)}</td>
    <td>${dinero(p.valor)}</td><td class="${signo(p.pnl)}">${dinero(p.pnl)} (${pct(p.rentabilidad)})</td></tr>`).join("")
    : `<tr><td colspan="6" style="text-align:center;color:var(--suave)">Todo en efectivo</td></tr>`;
  const etiquetas = ["Efectivo", ...e.posiciones.map((p) => p.simbolo)];
  const datos = [e.efectivo, ...e.posiciones.map((p) => p.valor)];
  const colores = ["#9aa4b2", "#2a5bd7", "#0f8a4f", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#65a30d", "#b45309"];
  if (!reparto) {
    reparto = new Chart($("#reparto"), {
      type: "doughnut",
      data: { labels: etiquetas, datasets: [{ data: datos, backgroundColor: colores, borderWidth: 0 }] },
      options: { maintainAspectRatio: false, plugins: { legend: { position: "right", labels: { color: css("--texto") } } } },
    });
  } else {
    reparto.data.labels = etiquetas;
    reparto.data.datasets[0].data = datos;
    reparto.update("none");
  }
}

function pintarNoticias(e) {
  const panel = $("#panel-noticias");
  panel.hidden = e.cuenta === "reglas" || !conClaude(e) || e.config.modo_mercado !== "real";
  if (panel.hidden) return;
  const valores = Object.entries(e.noticias || {});
  $("#nota-noticias").textContent = valores.length
    ? `Titulares de Yahoo Finance (últimos 3 días) que Claude recibe al decidir; de los marcados «leída» lee también el principio del artículo. Actualizados: ${e.noticias_hora}.`
    : "Aún no hay titulares: se leen la próxima vez que Claude decida.";
  const enlace = (n) => /^https:\/\//.test(n.enlace || "")
    ? `<a href="${esc(n.enlace)}" target="_blank" rel="noopener noreferrer">${esc(n.titulo)}</a>` : esc(n.titulo);
  $("#noticias").innerHTML = valores.map(([s, lista]) => `
    <li><strong>${esc(s)}</strong><ul>${lista.map((n) => `
      <li>${enlace(n)} <span class="meta">${esc(n.fuente)} · hace ${esc(n.hace)}</span>${n.leida
        ? ' <span class="leida" title="Claude ha leído el principio del artículo">leída</span>' : ""}</li>`).join("")}</ul></li>`).join("");
}

function pintarMercado(e) {
  $("#t-mercado tbody").innerHTML = e.mercado.map((m) => `
    <tr><td>${esc(m.simbolo)}</td><td>${num(m.precio)}</td><td class="${signo(m.var_1d)}">${pct(m.var_1d)}</td>
    <td class="${signo(m.momentum20)}">${pct(m.momentum20)}</td><td>${num(m.rsi14, 0)}</td>
    <td class="${m.tendencia === "alcista" ? "pos" : m.tendencia === "bajista" ? "neg" : ""}">${m.tendencia ?? "–"}</td>
    <td class="${m.abierto ? "pos" : ""}" title="${esc(m.hora ? "Cotización de " + m.hora : "")}">${m.abierto ? "Abierta" : "Cerrada"}</td>
    <td>${m.fuente === "yahoo" ? "Yahoo (real)" : "Sintético"}</td></tr>`).join("");
}

async function pintarGrafico() {
  const h = await api("/api/historial");
  const etiquetas = h.map((x) => x.fecha);
  const series = [
    { label: "Agente", data: h.map((x) => x.valor), borderColor: css("--acento"), backgroundColor: "transparent", borderWidth: cuenta === "agente" ? 2.5 : 1.25, pointRadius: 0, tension: 0.15 },
    { label: "Solo reglas (paralela)", data: h.map((x) => x.valor_reglas), borderColor: "#d08a1e", borderWidth: cuenta === "reglas" ? 2.5 : 1.25, pointRadius: 0, tension: 0.15, spanGaps: true },
    { label: "Comprar y mantener SPY", data: h.map((x) => x.referencia), borderColor: "#9aa4b2", borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
    { label: "Capital inicial", data: h.map(() => h[0]?.valor), borderColor: css("--borde"), borderWidth: 1, pointRadius: 0 },
  ];
  if (!grafico) {
    grafico = new Chart($("#grafico"), {
      type: "line",
      data: { labels: etiquetas, datasets: series },
      options: {
        maintainAspectRatio: false, animation: false, interaction: { mode: "index", intersect: false },
        scales: {
          x: { ticks: { color: css("--suave"), maxTicksLimit: 8 }, grid: { display: false } },
          y: { ticks: { color: css("--suave"), callback: (v) => v + " " + simbolo() }, grid: { color: css("--borde") } },
        },
        plugins: { legend: { labels: { color: css("--texto") } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${dinero(c.parsed.y)}` } } },
      },
    });
  } else {
    grafico.data.labels = etiquetas;
    series.forEach((s, i) => { grafico.data.datasets[i].data = s.data; grafico.data.datasets[i].borderWidth = s.borderWidth; });
    grafico.update("none");
  }
}

const POSTURAS = {
  comprar: { txt: "Comprar", cls: "pos" }, vender: { txt: "Vender", cls: "neg" }, mantener: { txt: "Mantener", cls: "" },
  vigilar: { txt: "Vigilar", cls: "vigilar" }, evitar: { txt: "Evitar", cls: "suave" },
};
const estrellas = (n) => n ? "★".repeat(n) + "☆".repeat(5 - n) : "–";

// Cada acción de una decisión con su explicación: compras y ventas ejecutadas, posiciones que
// mantiene y órdenes que los límites de riesgo no dejaron pasar.
function accionesDecision(x) {
  const filas = x.ordenes.map((o) => {
    const compra = o.accion === "compra";
    const cuanto = compra ? dinero(o.importe) : (o.fraccion >= 1 ? "toda la posición" : Math.round(o.fraccion * 100) + " %");
    return `<li class="accion"><span class="chip ${compra ? "pos" : "neg"}">${compra ? "Compra" : "Venta"}</span>
      <strong>${esc(o.simbolo)}</strong> <span class="meta">${cuanto}</span><div class="porque">${esc(o.motivo || "Sin explicación")}</div></li>`;
  });
  const operados = new Set(x.ordenes.map((o) => o.simbolo));
  for (const v of x.valoraciones || []) {
    if (v.postura !== "mantener" || operados.has(v.simbolo)) continue;
    filas.push(`<li class="accion"><span class="chip">Mantiene</span> <strong>${esc(v.simbolo)}</strong>
      <div class="porque">${esc(v.motivo)}</div></li>`);
  }
  for (const r of x.rechazos) {
    filas.push(`<li class="accion"><span class="chip">⛔ No se hizo</span> <span class="porque">${esc(r)}</span></li>`);
  }
  return filas.length ? `<ul class="acciones">${filas.join("")}</ul>`
    : `<div class="meta">No compra ni vende nada en esta decisión.</div>`;
}

async function pintarDecisiones() {
  const d = await api(`/api/decisiones?limite=30&cuenta=${cuenta}`);
  $("#decisiones").innerHTML = d.length ? d.map((x) => `
    <li><div class="meta">${esc(x.fecha)} · ${{ claude: "🧠 Opinión de Claude", hibrido: "📐 Reglas con la opinión de Claude", riesgo: "🛡 Límites de riesgo" }[x.decisor] || "📐 Reglas"}</div>
    ${accionesDecision(x)}
    <div class="vision"><span class="meta">Visión general:</span> ${esc(x.razonamiento)}</div></li>`).join("")
    : cuenta === "reglas"
    ? `<li class="meta">La cartera de solo reglas aún no ha tomado decisiones. Decidirá en cuanto abra alguna bolsa.</li>`
    : `<li class="meta">El agente aún no ha tomado decisiones. Operará en cuanto abra alguna bolsa (Madrid 9:00–17:30, Nueva York 15:30–22:00, hora española).</li>`;
}

async function pintarOportunidades() {
  const d = await api(`/api/oportunidades?cuenta=${cuenta}`);
  const con = d.filter((x) => x.postura);
  $("#nota-oportunidades").textContent = con.length
    ? `Última opinión ${cuenta === "reglas" ? "de las reglas" : "del agente"} sobre cada valor, de más a menos interesante. `
      + "«Comprar»: entra ahora o en cuanto abra su bolsa; «Vigilar»: interesante, pero aún no es el momento."
    : `Aún no hay opiniones: aparecen la próxima vez que ${cuenta === "reglas" ? "decidan las reglas" : "decida el agente"}.`;
  $("#t-oport tbody").innerHTML = d.map((x) => {
    const p = POSTURAS[x.postura];
    return `<tr><td><strong>${esc(x.simbolo)}</strong>${x.en_cartera ? ' <span class="chip">en cartera</span>' : ""}
      <div class="meta">${esc(x.nombre || "")}</div></td>
    <td>${p ? `<span class="chip ${p.cls}">${p.txt}</span>` : "–"}</td>
    <td class="estrellas" title="${x.interes ? x.interes + " de 5" : ""}">${estrellas(x.interes)}</td>
    <td class="porque">${esc(x.motivo || "")}</td>
    <td>${num(x.precio)}</td><td class="${signo(x.var_1d)}">${pct(x.var_1d)}</td>
    <td class="meta">${esc(x.fecha || "")}</td></tr>`;
  }).join("");
}

async function pintarOperaciones() {
  const ops = await api(`/api/operaciones?limite=100&cuenta=${cuenta}`);
  $("#t-ops tbody").innerHTML = ops.map((o) => `
    <tr><td>${esc(o.fecha)}</td><td class="${o.accion === "compra" ? "pos" : "neg"}">${o.accion}</td><td>${esc(o.simbolo)}</td>
    <td>${dinero(o.importe)}</td><td>${dinero(o.comision)}</td><td class="${signo(o.pnl)}">${o.pnl == null ? "–" : dinero(o.pnl)}</td>
    <td>${esc(o.decisor)}</td><td class="motivo">${esc(o.motivo)}</td></tr>`).join("");
}

async function refrescar() {
  try {
    const e = await api(`/api/estado?cuenta=${cuenta}`);
    moneda = e.moneda || "USD";
    pintarPestanas(e);
    atras = { e, recibido: Date.now() };
    pintarCuentaAtras();
    pintarKPIs(e); pintarComparacion(e); pintarPosiciones(e); pintarMercado(e); pintarNoticias(e);
    await Promise.all([pintarGrafico(), pintarDecisiones(), pintarOportunidades(), pintarOperaciones()]);
  } catch (err) {
    $("#avisos").innerHTML = `<div>No se pudo conectar con el servidor: ${esc(err.message)}</div>`;
  }
}

async function accion(boton, fn) {
  boton.disabled = true;
  try { await fn(); await refrescar(); } finally { boton.disabled = false; }
}

$("#btn-paso").onclick = (ev) => accion(ev.target, () => api("/api/ciclo", "POST"));
$("#btn-20").onclick = (ev) => accion(ev.target, () => api("/api/ciclo?n=20", "POST"));
$("#btn-auto").onclick = (ev) => accion(ev.target, () => api(`/api/auto?activo=${!auto}&velocidad=${$("#velocidad").value}`, "POST"));
$("#velocidad").onchange = () => auto && api(`/api/auto?activo=true&velocidad=${$("#velocidad").value}`, "POST");
$("#btn-reset").onclick = (ev) => confirm("¿Reiniciar la simulación con el capital inicial? Se borra el historial.")
  && accion(ev.target, () => api("/api/reiniciar", "POST"));

$("#modelo").onchange = () => guardarAjustes({ modelo: $("#modelo").value });
$("#claude-cada").onchange = () => {
  const v = $("#claude-cada").value;
  guardarAjustes(v === "eventos" ? { claude_modo: "eventos" } : { claude_modo: "ciclos", claude_cada: Number(v) });
};

$("#btn-claude").onclick = async () => {
  if ($("#btn-claude").classList.contains("conectado")) {
    if (!confirm("Claude está conectado. ¿Quieres desconectarlo para cambiar la clave?")) return;
    await api("/api/clave", "DELETE");
    await refrescar();
  }
  $("#clave").value = ""; $("#clave-msg").textContent = "";
  $("#dlg-claude").showModal();
};
$("#clave-guardar").onclick = async (ev) => {
  ev.preventDefault();
  const b = ev.target, msg = $("#clave-msg");
  b.disabled = true; msg.textContent = "Comprobando la clave con una llamada de prueba…";
  try {
    const r = await fetch("/api/clave", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clave: $("#clave").value }) });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      msg.textContent = "❌ " + (typeof d.detail === "string" ? d.detail : "No se pudo guardar la clave.");
      return;
    }
    msg.textContent = "✅ Conectado. Claude decidirá en el próximo ciclo con mercado abierto.";
    setTimeout(() => $("#dlg-claude").close(), 1500);
    await refrescar();
  } finally { b.disabled = false; }
};

refrescar();
setInterval(refrescar, 2000);
