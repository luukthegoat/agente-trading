const $ = (s) => document.querySelector(s);
const eur = (v) => v == null ? "–" : v.toLocaleString("es-ES", { style: "currency", currency: "EUR" });
const pct = (v) => v == null ? "–" : (v >= 0 ? "+" : "") + (v * 100).toFixed(2).replace(".", ",") + " %";
const signo = (v) => v == null ? "" : v >= 0 ? "pos" : "neg";
const num = (v, d = 2) => v == null ? "–" : v.toLocaleString("es-ES", { maximumFractionDigits: d });
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

let grafico, reparto, auto = false, modo = null;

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

function pintarKPIs(e) {
  prepararControles(e);
  const real = e.config.modo_mercado === "real";
  const consultas = e.config.decisor === "claude" ? ` · ${e.config.consultas_hoy}/${e.config.claude_max_dia} consultas hoy` : "";
  $("#cfg").textContent = `Decisor: ${e.config.decisor}${e.config.modelo ? " (" + e.config.modelo + ")" : ""}${consultas} · broker: ${e.config.broker} · ${real ? "mercado real" : "histórico (pruebas)"}`;
  const est = $("#estado-mercado");
  if (real) {
    est.className = "estado " + (e.mercado_abierto ? "abierto" : "cerrado");
    est.textContent = e.mercado_abierto ? "● Mercado abierto" : "○ Mercados cerrados";
    est.title = e.ultimo_ciclo ? `Última comprobación: ${e.ultimo_ciclo}` : "";
  } else {
    est.className = "estado"; est.textContent = "Histórico"; est.title = "";
  }
  $("#k-valor").textContent = eur(e.valor_total);
  $("#k-rent").innerHTML = `<span class="${signo(e.rentabilidad)}">${pct(e.rentabilidad)}</span> desde ${eur(e.capital_inicial)}`;
  $("#k-efectivo").textContent = eur(e.efectivo);
  $("#k-invertido").textContent = `Invertido: ${eur(e.invertido)}`;
  $("#k-ref").textContent = eur(e.referencia);
  const vs = e.referencia ? e.valor_total / e.referencia - 1 : null;
  $("#k-vsref").innerHTML = `Agente vs índice: <span class="${signo(vs)}">${pct(vs)}</span>`;
  $("#k-dd").innerHTML = `<span class="neg">${pct(e.max_drawdown)}</span>`;
  $("#k-fecha").textContent = real
    ? `Comprobado ${e.ultimo_ciclo ?? "–"} · ${e.ciclos} ciclos operando`
    : `Sesión ${e.fecha} · ciclo ${e.ciclos}`;
  const o = e.operaciones;
  $("#k-ops").textContent = o.n;
  const acierto = o.cerradas ? Math.round(o.ganadoras / o.cerradas * 100) + " % ganadoras" : "sin ventas aún";
  $("#k-com").textContent = `Comisiones ${eur(o.comisiones)} · ${acierto}`;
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

function pintarComparacion(e) {
  const c = e.comparacion;
  if (!c) return;
  const filas = [
    [c.claude_activo ? "🧠 Agente (Claude)" : "📐 Agente (reglas)", c.agente],
    ["📐 Solo reglas", c.reglas],
    ["📈 Comprar y mantener SPY", c.spy],
  ];
  const sharpe = (v) => v == null ? "–" : v.toFixed(2).replace(".", ",");
  $("#t-comp tbody").innerHTML = filas.map(([n, m]) => `<tr><td>${n}</td>
    <td class="${signo(m.rentabilidad)}">${pct(m.rentabilidad)}</td><td class="neg">${pct(m.max_drawdown)}</td>
    <td>${m.volatilidad == null ? "–" : pct(m.volatilidad).replace("+", "")}</td><td>${sharpe(m.sharpe)}</td>
    <td>${m.operaciones ?? "–"}</td><td>${m.comisiones == null ? "–" : eur(m.comisiones)}</td></tr>`).join("");
  const dias = c.agente.dias;
  $("#comp-nota").textContent = (c.claude_activo
      ? "Misma cartera de partida y mismos precios; la única diferencia es quién decide."
      : "Sin Claude conectado, las dos carteras siguen las mismas reglas y deberían coincidir.")
    + ` Desde ${c.desde ?? "–"} (${dias} día${dias === 1 ? "" : "s"}).`
    + (dias < 5 ? " Sharpe y volatilidad aparecen con 5 días de datos; para sacar conclusiones hacen falta semanas." : "");
}

function pintarPosiciones(e) {
  $("#t-pos tbody").innerHTML = e.posiciones.length ? e.posiciones.map((p) => `
    <tr><td>${esc(p.simbolo)}</td><td>${num(p.cantidad, 4)}</td><td>${num(p.coste_medio)}</td><td>${num(p.precio)}</td>
    <td>${eur(p.valor)}</td><td class="${signo(p.pnl)}">${eur(p.pnl)} (${pct(p.rentabilidad)})</td></tr>`).join("")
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
    { label: "Agente", data: h.map((x) => x.valor), borderColor: css("--acento"), backgroundColor: "transparent", borderWidth: 2, pointRadius: 0, tension: 0.15 },
    { label: "Solo reglas (paralela)", data: h.map((x) => x.valor_reglas), borderColor: "#d08a1e", borderWidth: 1.5, pointRadius: 0, tension: 0.15, spanGaps: true },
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
          y: { ticks: { color: css("--suave"), callback: (v) => v + " €" }, grid: { color: css("--borde") } },
        },
        plugins: { legend: { labels: { color: css("--texto") } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${eur(c.parsed.y)}` } } },
      },
    });
  } else {
    grafico.data.labels = etiquetas;
    series.forEach((s, i) => (grafico.data.datasets[i].data = s.data));
    grafico.update("none");
  }
}

async function pintarDecisiones() {
  const d = await api("/api/decisiones?limite=30");
  $("#decisiones").innerHTML = d.length ? d.map((x) => `
    <li><div class="meta">${esc(x.fecha)} · ${{ claude: "🧠 Claude", riesgo: "🛡 Límites de riesgo" }[x.decisor] || "📐 Reglas"}</div>
    <div>${esc(x.razonamiento)}</div>
    ${x.ordenes.map((o) => `<span class="chip ${o.accion === "compra" ? "pos" : "neg"}">${o.accion} ${esc(o.simbolo)}${o.accion === "compra" ? " " + eur(o.importe) : " " + Math.round(o.fraccion * 100) + " %"}</span>`).join("")}
    ${x.rechazos.map((r) => `<span class="chip">⛔ ${esc(r)}</span>`).join("")}</li>`).join("")
    : `<li class="meta">El agente aún no ha tomado decisiones. Operará en cuanto abra alguna bolsa (Madrid 9:00–17:30, Nueva York 15:30–22:00, hora española).</li>`;
}

async function pintarOperaciones() {
  const ops = await api("/api/operaciones?limite=100");
  $("#t-ops tbody").innerHTML = ops.map((o) => `
    <tr><td>${esc(o.fecha)}</td><td class="${o.accion === "compra" ? "pos" : "neg"}">${o.accion}</td><td>${esc(o.simbolo)}</td>
    <td>${eur(o.importe)}</td><td>${eur(o.comision)}</td><td class="${signo(o.pnl)}">${o.pnl == null ? "–" : eur(o.pnl)}</td>
    <td>${esc(o.decisor)}</td><td class="motivo">${esc(o.motivo)}</td></tr>`).join("");
}

async function refrescar() {
  try {
    const e = await api("/api/estado");
    pintarKPIs(e); pintarComparacion(e); pintarPosiciones(e); pintarMercado(e);
    await Promise.all([pintarGrafico(), pintarDecisiones(), pintarOperaciones()]);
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
