const $ = (s) => document.querySelector(s);
const eur = (v) => v == null ? "–" : v.toLocaleString("es-ES", { style: "currency", currency: "EUR" });
const pct = (v) => v == null ? "–" : (v >= 0 ? "+" : "") + (v * 100).toFixed(2).replace(".", ",") + " %";
const signo = (v) => v == null ? "" : v >= 0 ? "pos" : "neg";
const num = (v, d = 2) => v == null ? "–" : v.toLocaleString("es-ES", { maximumFractionDigits: d });
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

let grafico, reparto, auto = false;

async function api(ruta, metodo = "GET") {
  const r = await fetch(ruta, { method: metodo });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function pintarKPIs(e) {
  $("#cfg").textContent = `Decisor: ${e.config.decisor}${e.config.modelo ? " (" + e.config.modelo + ")" : ""} · mercado: ${e.config.modo_mercado} · precios: ${e.config.fuente_precios}`;
  $("#k-valor").textContent = eur(e.valor_total);
  $("#k-rent").innerHTML = `<span class="${signo(e.rentabilidad)}">${pct(e.rentabilidad)}</span> desde ${eur(e.capital_inicial)}`;
  $("#k-efectivo").textContent = eur(e.efectivo);
  $("#k-invertido").textContent = `Invertido: ${eur(e.invertido)}`;
  $("#k-ref").textContent = eur(e.referencia);
  const vs = e.referencia ? e.valor_total / e.referencia - 1 : null;
  $("#k-vsref").innerHTML = `Agente vs índice: <span class="${signo(vs)}">${pct(vs)}</span>`;
  $("#k-dd").innerHTML = `<span class="neg">${pct(e.max_drawdown)}</span>`;
  $("#k-fecha").textContent = `Sesión ${e.fecha} · ciclo ${e.ciclos}`;
  const o = e.operaciones;
  $("#k-ops").textContent = o.n;
  const acierto = o.cerradas ? Math.round(o.ganadoras / o.cerradas * 100) + " % ganadoras" : "sin ventas aún";
  $("#k-com").textContent = `Comisiones ${eur(o.comisiones)} · ${acierto}`;
  $("#avisos").innerHTML = (e.avisos || []).map((a) => `<div>⚠ ${esc(a)}</div>`).join("")
    + (e.fin_historico ? "<div>Fin del histórico: pulsa Reiniciar para volver a empezar.</div>" : "");
  auto = e.auto;
  $("#btn-auto").textContent = auto ? "⏸ Pausar" : "▶ Piloto automático";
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
    <td>${m.fuente === "yahoo" ? "Yahoo (real)" : "Sintético"}</td></tr>`).join("");
}

async function pintarGrafico() {
  const h = await api("/api/historial");
  const etiquetas = h.map((x) => x.fecha);
  const series = [
    { label: "Agente", data: h.map((x) => x.valor), borderColor: css("--acento"), backgroundColor: "transparent", borderWidth: 2, pointRadius: 0, tension: 0.15 },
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
    <li><div class="meta">${esc(x.fecha)} · ${x.decisor === "claude" ? "🧠 Claude" : "📐 Reglas"}</div>
    <div>${esc(x.razonamiento)}</div>
    ${x.ordenes.map((o) => `<span class="chip ${o.accion === "compra" ? "pos" : "neg"}">${o.accion} ${esc(o.simbolo)}${o.accion === "compra" ? " " + eur(o.importe) : " " + Math.round(o.fraccion * 100) + " %"}</span>`).join("")}
    ${x.rechazos.map((r) => `<span class="chip">⛔ ${esc(r)}</span>`).join("")}</li>`).join("")
    : `<li class="meta">El agente aún no ha tomado decisiones. Pulsa «Avanzar» o activa el piloto automático.</li>`;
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
    pintarKPIs(e); pintarPosiciones(e); pintarMercado(e);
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

refrescar();
setInterval(refrescar, 2000);
