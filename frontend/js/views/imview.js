// Intermarket: Gold / DXY / Oil / US 10Y on one screen, the way a gold trader reads them together.
// Swing turns are marked on each chart; turns that line up (gold top = dollar & oil bottom, or the
// reverse) are circled, and a written read explains what the markets are saying.
import { esc } from "../util.js";
import { api } from "../api.js";

const PANES = [
  { label: "GOLD", title: "Gold (XAUUSD) · 15m" },
  { label: "DXY", title: "US Dollar Index (DXY) · 30m" },
  { label: "OIL", title: "US Oil (WTI) · 15m" },
  { label: "T10", title: "US 10-Year Yield · daily" },
];
let viewEl = null, timer = null;
const charts = {};                  // label -> { chart, series, byTime: Map }
let syncing = false;
let lastA = null;
const MODES = { intraday: "Intraday", daily: "Daily", weekly: "Weekly" };
const TF_NAME = { M15: "15m", M30: "30m", H1: "1h", H4: "4h", D1: "1D" };
let mode = (() => { try { return localStorage.getItem("vd.iv.mode") || "intraday"; } catch { return "intraday"; } })();

const localShift = () => -new Date().getTimezoneOffset() * 60;          // seconds east of UTC
const toLocal = (t, off) => t - (off || 0) * 3600 + localShift();       // broker stamp -> your clock
const hm = (t) => new Date((t - localShift()) * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

function makeChart(box, daily) {
  return LightweightCharts.createChart(box, {
    autoSize: true,
    layout: { background: { color: "#04060d" }, textColor: "#9aa4b8", fontSize: 11 },
    grid: { vertLines: { color: "rgba(255,255,255,.025)" }, horzLines: { color: "rgba(255,255,255,.035)" } },
    rightPriceScale: { borderColor: "rgba(255,255,255,.1)" },
    timeScale: { borderColor: "rgba(255,255,255,.1)", timeVisible: !daily, secondsVisible: false },
    crosshair: { mode: 0 },
  });
}

function shell() {
  viewEl.innerHTML = `
    <div class="iv-modes">${Object.entries(MODES).map(([k, v]) => `<button type="button" class="${k === mode ? "on" : ""}" data-ivmode="${k}">${v}</button>`).join("")}
      <span class="mut">Intraday = 15m charts, last 2 days · Daily = 1h, last 10 days · Weekly = 4h, last 2 months</span></div>
    <div class="card iv-read" id="iv-read"><div class="empty-note">Reading the markets…</div></div>
    <div class="iv-grid">${PANES.map((p) => `
      <div class="card iv-pane"><div class="iv-head"><b id="iv-title-${p.label}">${esc(p.title)}</b><span class="iv-last" id="iv-last-${p.label}"></span></div>
        <div class="iv-chart" id="iv-${p.label}"></div></div>`).join("")}
    </div>
    <div class="mut iv-foot">Small dots = swing turns. Big circles = the turn where gold and the dollar / oil reversed together.
      Times are your local time. This describes what the markets did — it is not a trade signal.</div>`;
}

function syncCrosshair() {
  const intraday = ["GOLD", "DXY", "OIL"].filter((l) => charts[l]);
  for (const l of intraday) {
    charts[l].chart.subscribeCrosshairMove((p) => {
      if (syncing) return;
      syncing = true;
      for (const o of intraday) {
        if (o === l) continue;
        const c = charts[o];
        if (!p || p.time == null) { c.chart.clearCrosshairPosition(); continue; }
        // nearest bar at or before the hovered time
        let best = null;
        for (const [t, v] of c.byTime) { if (t <= p.time && (!best || t > best[0])) best = [t, v]; }
        if (best) c.chart.setCrosshairPosition(best[1], best[0], c.series); else c.chart.clearCrosshairPosition();
      }
      syncing = false;
    });
  }
}

async function loadCharts(a) {
  const off = a.offset_h;
  for (const lab of ["GOLD", "DXY", "OIL"]) {
    let r;
    try { r = await api.imBars(lab, mode); } catch { continue; }
    const box = viewEl?.querySelector(`#iv-${lab}`);
    if (!box) return;
    if (!charts[lab]) {
      const chart = makeChart(box, false);
      const series = chart.addCandlestickSeries({ upColor: "#2bd0e0", downColor: "#f05656", borderVisible: false,
        wickUpColor: "#2bd0e0", wickDownColor: "#f05656" });
      charts[lab] = { chart, series, byTime: new Map() };
    }
    const c = charts[lab];
    const data = r.bars.map((b) => ({ time: toLocal(b.time, r.offset_h ?? off), open: b.open, high: b.high, low: b.low, close: b.close }));
    c.byTime = new Map(data.map((d) => [d.time, d.close]));
    c.series.setData(data);
    const last = data[data.length - 1];
    const el = viewEl.querySelector(`#iv-last-${lab}`);
    if (el && last) el.textContent = `${r.symbol === "SYNTH:DXY" ? "synthetic DXY · " : (r.symbol ? r.symbol + " · " : "")}${last.close.toLocaleString(undefined, { maximumFractionDigits: lab === "DXY" ? 3 : 2 })}`;
    // markers: every swing turn small; the aligned turn big
    const m = a.markets[lab];
    const al = a.aligned;
    const big = al ? (lab === "GOLD" ? al.gold : al.with[lab]) : null;
    const marks = (m?.pivots || []).map((p) => {
      const isBig = big && p.time === big.time;
      return { time: toLocal(p.time, off), position: p.type === "H" ? "aboveBar" : "belowBar",
        color: isBig ? "#fbbf24" : p.type === "H" ? "rgba(240,86,86,.8)" : "rgba(43,208,224,.8)",
        shape: "circle", size: isBig ? 2.4 : 0.6, text: isBig ? (p.type === "H" ? "TOP" : "BOTTOM") : "" };
    }).filter((x) => c.byTime.has(x.time) || true).sort((x, y) => x.time - y.time);
    c.series.setMarkers(marks);
    const tEl = viewEl.querySelector(`#iv-title-${lab}`);
    if (tEl) tEl.textContent = PANES.find((p) => p.label === lab).title.replace(/·.*$/, `· ${TF_NAME[a.tf?.[lab]] || ""}`);
    // show the look-back window so the turns are in view (re-zoom when the mode changes)
    if (c.zoomed !== mode && data.length) {
      c.chart.timeScale().setVisibleRange({ from: last.time - (a.lookback_h || 48) * 3600, to: last.time + 3600 });
      c.zoomed = mode;
    }
  }
  // US 10Y daily
  const t = a.ten_year;
  if (t && viewEl?.querySelector("#iv-T10")) {
    if (!charts.T10) {
      const chart = makeChart(viewEl.querySelector("#iv-T10"), true);
      const series = chart.addLineSeries({ color: "#f5c542", lineWidth: 2, priceFormat: { type: "price", precision: 2, minMove: 0.01 } });
      charts.T10 = { chart, series, byTime: new Map() };
    }
    charts.T10.series.setData(t.series);
    charts.T10.series.setMarkers([{ time: t.high_90d.time, position: "aboveBar", color: "#fbbf24", shape: "circle", size: 1.2, text: "90d high" }]);
    const el = viewEl.querySelector("#iv-last-T10");
    if (el) el.textContent = `${t.last.value.toFixed(2)}% · ${t.chg_1d_bp >= 0 ? "+" : ""}${t.chg_1d_bp} bp today`;
  }
}

function renderRead(a) {
  const el = viewEl?.querySelector("#iv-read");
  if (!el) return;
  const al = a.aligned;
  const turn = al ? `<div class="iv-turn">
      <span class="iv-chip ${al.gold.type === "H" ? "bear" : "bull"}">Gold ${al.gold.type === "H" ? "TOP" : "BOTTOM"} · ${hm(toLocal(al.gold.time, a.offset_h))}</span>
      ${Object.entries(al.with).map(([l, p]) => `<span class="iv-chip">${l === "DXY" ? "DXY" : "Oil"} ${p.type === "H" ? "top" : "bottom"} · ${hm(toLocal(p.time, a.offset_h))}</span>`).join("")}
      <span class="iv-chip ${al.strength === "strong" ? "strong" : ""}">${al.strength === "strong" ? "all three turned together" : "partly aligned"}</span>
      <span class="mut iv-moves">since then: ${Object.entries(al.moves).map(([k, v]) => `${k === "GOLD" ? "Gold" : k === "DXY" ? "DXY" : "Oil"} <b class="${v > 0 ? "pos" : v < 0 ? "neg" : ""}">${v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%"}</b>`).join(" · ")}</span>
    </div>` : "";
  el.innerHTML = `<div class="card-title">What the markets are saying about gold <span class="mut" style="text-transform:none;letter-spacing:0">updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span></div>
    ${turn}
    <ul class="iv-list">${a.read.map((r) => `<li class="${r.tone}">${esc(r.text)}</li>`).join("")}</ul>`;
}

async function load() {
  let a;
  try { a = await api.imAnalysis(mode); } catch (e) {
    const el = viewEl?.querySelector("#iv-read");
    if (el) el.innerHTML = `<div class="empty-note">Couldn't read the markets: ${esc(e.message)}</div>`;
    return;
  }
  if (!viewEl) return;
  lastA = a;
  renderRead(a);
  await loadCharts(a);
}

export async function render(el) {
  teardown();
  viewEl = el;
  if (!window.LightweightCharts) { el.innerHTML = `<div class="card"><div class="empty-note">Chart library not loaded.</div></div>`; return; }
  shell();
  el.onclick = (e) => {
    const b = e.target.closest("[data-ivmode]");
    if (!b || b.dataset.ivmode === mode) return;
    mode = b.dataset.ivmode;
    try { localStorage.setItem("vd.iv.mode", mode); } catch { /* private mode */ }
    el.querySelectorAll("[data-ivmode]").forEach((x) => x.classList.toggle("on", x.dataset.ivmode === mode));
    load();
  };
  await load();
  syncCrosshair();
  timer = setInterval(load, 60000);
}

export function teardown() {
  clearInterval(timer); timer = null; viewEl = null;
  for (const k of Object.keys(charts)) { try { charts[k].chart.remove(); } catch { /* gone */ } delete charts[k]; }
}
