import { money, pnlClass, num, esc, sourceOf, closedBy, fmtDur } from "../util.js";
import { api } from "../api.js";
import { state } from "../store.js";
import { toast, viewAmount } from "../util.js";
import { breakdownHtml, fillBreakdown, fillMarketMove, loadAll } from "./report-breakdown.js";
import { perfHtml, fillPerf } from "./report-perf.js";

// "All days": every trading day in one table (full history), month subtotals, click a day to open it
let allDaysOpen = (() => { try { return localStorage.getItem("vd.allDays") === "1"; } catch { return false; } })();
const DAY_NOTE = "* day-open balance is estimated from today's balance minus the P&amp;L since, so deposits/withdrawals are not accounted for.";
const ALL_NOTE = "Totals over every trading day listed below (all history the desk has). Pick a day, or click 📋 All days again, to go back to one day.";

// the four cards at the top of the Daily report, summed over every day instead of one
function allKpisHtml(all) {
  const closes = all.flatMap((d) => d.closes);
  const tot = all.reduce((s, d) => s + d.pnl, 0);
  const n = all.reduce((s, d) => s + (d.trades ?? d.closes.length), 0);
  const wins = closes.filter((c) => c.pnl > 0).length;
  const lots = all.reduce((s, d) => s + (d.lots ?? d.closes.reduce((t, c) => t + (c.volume || 0), 0)), 0);
  const pips = closes.reduce((s, c) => s + (c.net_pips || 0), 0);
  const mfe = closes.reduce((s, c) => s + (c.mfe_pips || 0), 0);
  let heat = 0, heatDay = null;
  for (const d of all) for (const c of d.closes) if ((c.mae_usd || 0) < heat) { heat = c.mae_usd; heatDay = d.date; }
  const avg = all.length ? tot / all.length : 0;
  const when = heatDay ? new Date(heatDay + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }) : "";
  return `
      ${kpi("All days P&amp;L", `<span class="${pnlClass(tot)}">${money(tot, { sign: true })}</span>`,
            `${all.length} trading day${all.length === 1 ? "" : "s"} · avg <span class="${pnlClass(avg)}">${money(avg, { sign: true })}</span> a day`)}
      ${kpi("Trades", `${n}`, `${wins}W / ${closes.length - wins}L · ${closes.length ? Math.round((wins / closes.length) * 100) : 0}% win · ${num(lots)} lots`)}
      ${kpi("Pips/points kept", `<span class="${pnlClass(pips)}">${fmtPips(pips)}</span>`,
            `of +${num(mfe, 1)} available${mfe > 0 ? " · " + ((pips / mfe) * 100).toFixed(0) + "% captured" : ""}`)}
      ${kpi("Deepest heat", `<span class="${heat < -0.005 ? "neg" : "mut"}">${money(heat)}</span>`,
            `worst single trade underwater${when ? " · " + when : ""}`)}`;
}

async function fillAllDays(el, days, pick, dayKpis) {
  const box = el.querySelector("#rep-alldays-box");
  if (!box) return;
  box.hidden = !allDaysOpen;
  const kp = el.querySelector("#rep-kpis"), note = el.querySelector("#rep-kpi-note");
  el.querySelector("#rep-day")?.classList.toggle("ad-dim", allDaysOpen);
  if (!allDaysOpen) {
    if (kp) kp.innerHTML = dayKpis;
    if (note) note.innerHTML = DAY_NOTE;
    return;
  }
  if (kp) kp.innerHTML = allKpisHtml(days);              // straight away from the loaded days...
  if (note) note.innerHTML = ALL_NOTE;
  if (!box.children.length) box.innerHTML = `<div class="empty-note">Loading every trading day…</div>`;
  let hist = [], short = "";
  try { hist = await loadAll(); } catch { short = " (full history unavailable: last 30 days only)"; }
  if (!box.isConnected) return;
  const byDate = new Map(hist.map((d) => [d.date, d]));
  for (const d of days) byDate.set(d.date, d);
  const all = [...byDate.values()].sort((a, b) => b.date.localeCompare(a.date));
  if (!allDaysOpen) return;                               // switched back while history was loading
  if (kp?.isConnected) kp.innerHTML = allKpisHtml(all);   // ...then from the full history
  const loaded = new Set(days.map((d) => d.date));
  const row = (d) => {
    const n = d.closes.length, w = d.closes.filter((c) => c.pnl > 0).length;
    const lots = d.closes.reduce((s, c) => s + (c.volume || 0), 0);
    const pips = d.closes.reduce((s, c) => s + (c.net_pips || 0), 0);
    const can = loaded.has(d.date);
    return `<tr class="${d.date === selected ? "ad-sel" : ""}${can ? " ad-go" : ""}" ${can ? `data-ad-day="${d.date}" title="Open this day in the report"` : `title="Older than the 30 days the report loads: shown here only"`}>
      <td>${new Date(d.date + "T00:00:00").toLocaleDateString([], { weekday: "short", month: "short", day: "numeric", year: "numeric" })}</td>
      <td class="mono ${pnlClass(d.pnl)}"><b>${money(d.pnl, { sign: true })}</b></td>
      <td class="mono">${n}</td><td class="mono">${w}W / ${n - w}L</td>
      <td class="mono">${n ? Math.round((w / n) * 100) + "%" : "—"}</td>
      <td class="mono">${num(lots)}</td><td class="mono ${pnlClass(pips)}">${n ? fmtPips(pips) : "—"}</td></tr>`;
  };
  let body = "", month = "";
  for (const d of all) {
    const m = d.date.slice(0, 7);
    if (m !== month) {
      month = m;
      const md = all.filter((x) => x.date.startsWith(m));
      const mp = md.reduce((s, x) => s + x.pnl, 0), mt = md.reduce((s, x) => s + x.closes.length, 0);
      body += `<tr class="ad-month"><td colspan="7">${new Date(m + "-01T00:00:00").toLocaleDateString([], { month: "long", year: "numeric" })}
        · <b class="${pnlClass(mp)}">${money(mp, { sign: true })}</b> · ${md.length} day${md.length === 1 ? "" : "s"} · ${mt} trade${mt === 1 ? "" : "s"}</td></tr>`;
    }
    body += row(d);
  }
  const tot = all.reduce((s, d) => s + d.pnl, 0);
  const trades = all.reduce((s, d) => s + d.closes.length, 0);
  const wins = all.reduce((s, d) => s + d.closes.filter((c) => c.pnl > 0).length, 0);
  const green = all.filter((d) => d.pnl > 0).length, red = all.filter((d) => d.pnl < 0).length;
  box.innerHTML = `<div class="ad-sum">
      <div><span class="mut">All ${all.length} trading days${short}</span><b class="${pnlClass(tot)}">${money(tot, { sign: true })}</b></div>
      <div><span class="mut">Green / red days</span><b><span class="pos">${green}</span> / <span class="neg">${red}</span></b></div>
      <div><span class="mut">Trades</span><b>${trades} · ${trades ? Math.round((wins / trades) * 100) : 0}% win</b></div>
      <div><span class="mut">Average day</span><b class="${pnlClass(tot / (all.length || 1))}">${money(tot / (all.length || 1), { sign: true })}</b></div></div>
    <div class="table-wrap ad-scroll"><table class="bd-table ad-table">
      <thead><tr><th>Day</th><th>P&amp;L</th><th>Trades</th><th>W / L</th><th>Win rate</th><th>Lots</th><th>Pips/points</th></tr></thead>
      <tbody>${body}</tbody></table></div>
    <div class="mut bd-note">Broker trading days, newest first. Click a day from the last 30 days to open it above.
      Trades the broker archived (net only) are not listed.</div>`;
  box.querySelectorAll("[data-ad-day]").forEach((tr) => tr.onclick = () => pick(tr.dataset.adDay));
}

// Daily report: per-symbol P&L (as $ and as % of the day-open balance), how
// deep each trade went underwater, and how many pips/points it really kept.

let chart = null;
let realSeries = null;
let targetLine = null;
let targetPrice = null;
let selected = null;
let timer = null;
let viewEl = null;
const openSyms = new Set();      // symbol cards the user expanded, kept across refreshes
// "By symbol" period: the picked day, the last 7 / 30 calendar days, or the whole history
const SYM_SCOPES = { day: "This day", "1w": "1 week", "30d": "30 days", all: "All" };
let symScope = (() => { try { const v = localStorage.getItem("vd.symScope"); return v in SYM_SCOPES ? v : "day"; } catch { return "day"; } })();
let symMulti = false;            // more than one day shown: trade rows need their date
let symAll = null, symAllAt = 0; // full-history journal for "All", kept for a minute
async function symAllDays() {
  if (!symAll || Date.now() - symAllAt > 60000) {
    symAll = (await api.journal(400)).days || [];
    symAllAt = Date.now();
  }
  return symAll;
}

// Equity-curve range: 1D = the selected day (with live floating equity), 1W/1M/1Y = the real
// account balance over that many days, walked back from today's balance through every deal.
// "All" asks for the full history the desk loads (400 days of deals) and starts at the first one.
// "Today" = the 1D view pinned to the latest trading day; "Dates" = a from/to range you pick.
const RANGES = { "Today": 1, "1D": 1, "1W": 7, "1M": 30, "1Y": 365, "All": 400, "Dates": 0 };
let range = (() => { try { const r = localStorage.getItem("vd.eqRange"); return r in RANGES ? r : "1D"; } catch { return "1D"; } })();
const lsGet = (k) => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };
let dFrom = lsGet("vd.eqFrom"), dTo = lsGet("vd.eqTo");
const pad2 = (n) => String(n).padStart(2, "0");
const isoOf = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const todayIso = () => isoOf(new Date());
const isoDaysAgo = (n) => { const d = new Date(); d.setDate(d.getDate() - n); return isoOf(d); };
const isDay = () => range === "1D" || range === "Today";
// what the range buttons mean as an API query
function rangeQ(day) {
  if (isDay()) return { date: day };
  if (range === "Dates") return dFrom ? { start: dFrom, end: dTo } : { days: 30 };
  return { days: RANGES[range] };
}
const fmtD0 = (d) => (d ? new Date(d + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }) : "today");
function rangeLabel(day) {
  if (isDay()) return new Date(day + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" });
  if (range === "All") return "all history";
  if (range === "Dates") return dFrom ? `${fmtD0(dFrom)} → ${fmtD0(dTo)}` : "last 30 days (pick dates)";
  return "last " + { "1W": "7 days", "1M": "30 days", "1Y": "365 days" }[range];
}

const CHART_OPTS = (timeVisible) => ({
  autoSize: true,
  // cent account in $ view: the axis reads dollars too (the data itself stays in cents)
  localization: { priceFormatter: (p) => viewAmount(p).toFixed(2) },
  layout: { background: { color: "#04060d" }, textColor: "#9aa4b8" },
  grid: { vertLines: { color: "rgba(255,255,255,.025)" }, horzLines: { color: "rgba(255,255,255,.04)" } },
  rightPriceScale: { borderColor: "rgba(255,255,255,.1)" },
  timeScale: { borderColor: "rgba(255,255,255,.1)", timeVisible },
});

// the balance series; keeps the armed TARGET line inside the visible range
function addBalanceSeries() {
  return chart.addLineSeries({ color: "#2bd0e0", lineWidth: 2, lineType: 1,
    autoscaleInfoProvider: (orig) => {
      const r = orig();
      if (r && targetPrice != null) {
        r.priceRange.maxValue = Math.max(r.priceRange.maxValue, targetPrice * 1.005);
        r.priceRange.minValue = Math.min(r.priceRange.minValue, targetPrice);
      }
      return r;
    } });
}

// A desk restart (or a dropped tunnel) shows up as "Failed to fetch". Wait and retry
// instead of leaving the error on screen; real API errors (HTTP 4xx/5xx) are thrown at once.
const isNetErr = (e) => e instanceof TypeError || /failed to fetch|networkerror|load failed/i.test(e?.message || "");
async function withRetry(fn, onWait, tries = 8) {
  for (let i = 0; ; i++) {
    try { return await fn(); }
    catch (e) {
      if (!isNetErr(e) || i >= tries - 1) throw e;
      onWait?.(i + 1);
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
}
const WAIT_MSG = (n) => `<div class="empty-note">Desk not reachable (restarting?) — retrying… (${n})</div>`;

// ---- account statistics for the selected range (drop-down under the curve) ----
let rsOpen = (() => { try { return localStorage.getItem("vd.rsOpen") === "1"; } catch { return false; } })();

function rsCell(label, html, cls = "") {
  return `<div><span class="mut">${label}</span><b class="mono ${cls}">${html}</b></div>`;
}

async function fillRangeStats(el, day) {
  const box = el.querySelector("#rep-rs");
  if (!box) return;
  let s;
  try {
    s = await withRetry(() => api.rangeStats(rangeQ(day)),
      (n) => { if (box.isConnected) box.querySelector(".rs-sum").textContent = `desk not reachable — retrying… (${n})`; });
  } catch (e) {
    box.querySelector(".rs-sum").textContent = "couldn't load";
    box.querySelector(".rs-body").innerHTML = `<div class="empty-note">${esc(e.message)}</div>`;
    return;
  }
  if (!box.isConnected) return;
  const m = (v, sign = true) => (v == null ? "—" : money(v, { sign }));
  const p = (v) => (v == null ? "—" : v.toFixed(1) + "%");
  const dd = (d) => (d ? new Date(d + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" }) : "");
  const sideTxt = (x) => (x.trades ? `${x.trades} · <span class="${pnlClass(x.pnl)}">${money(x.pnl, { sign: true })}</span> · ${p(x.win_rate)}` : "—");
  box.querySelector(".rs-sum").innerHTML = s.trades
    ? `<span class="${pnlClass(s.net)}">${m(s.net)}</span> · ${s.trades} trades · ${p(s.win_rate)} win` +
      ` · PF ${s.profit_factor ?? "—"}`
    : "no trades in this range";
  box.querySelector(".rs-body").innerHTML = !s.trades && !s.deposits && !s.withdrawals
    ? `<div class="empty-note">No trades in this range.</div>` : `
    <div class="grid stats-grid">
      ${kpi("Net P&amp;L", `<span class="${pnlClass(s.net)}">${m(s.net)}</span>`,
            `${s.return_pct != null ? `<span class="${pnlClass(s.return_pct)}">${fmtPct(s.return_pct)}</span> on ` : ""}start ${m(s.start, false)} → ${m(s.end, false)}` +
            (s.archived_pnl ? `<br>incl. <span class="${pnlClass(s.archived_pnl)}">${m(s.archived_pnl)}</span> of trades the broker archived` : ""))}
      ${kpi("Win rate", p(s.win_rate), `${s.wins}W / ${s.losses}L · ${s.trades} trades`)}
      ${kpi("Profit factor", s.profit_factor ?? "—", `won ${m(s.gross_win)} / lost ${m(s.gross_loss)}`)}
      ${kpi("Max drawdown", `<span class="${s.max_dd < 0 ? "neg" : "mut"}">${m(s.max_dd)}</span>`,
            `${s.max_dd_pct ? Math.abs(s.max_dd_pct).toFixed(1) + "% of balance at the peak" : "no drawdown"} · closed trades`)}
      ${s.bot_trades ? kpi("Bots' max drawdown", `<span class="${s.bot_max_dd < 0 ? "neg" : "mut"}">${m(s.bot_max_dd)}</span>`,
            `${s.bot_max_dd_pct ? Math.abs(s.bot_max_dd_pct).toFixed(1) + "% of balance at the peak" : "no drawdown"} · ${s.bot_trades} bot trades, closed only`) : ""}
    </div>
    <div class="rs-group">Trades</div>
    <div class="rep-sum">
      ${rsCell("Avg win", m(s.avg_win), "pos")}
      ${rsCell("Avg loss", m(s.avg_loss), "neg")}
      ${rsCell("Payoff (win÷loss)", s.payoff ?? "—")}
      ${rsCell("Expectancy / trade", m(s.expectancy), pnlClass(s.expectancy))}
      ${rsCell("Best trade", m(s.best_trade), "pos")}
      ${rsCell("Worst trade", m(s.worst_trade), "neg")}
      ${rsCell("Win streak", s.win_streak)}
      ${rsCell("Loss streak", s.loss_streak, s.loss_streak >= 3 ? "neg" : "")}
      ${rsCell("Avg hold", fmtDur(s.avg_hold_sec))}
      ${rsCell("Lots traded", num(s.lots))}
      ${rsCell("Longs", sideTxt(s.long))}
      ${rsCell("Shorts", sideTxt(s.short))}
    </div>
    <div class="rs-group">Days &amp; costs</div>
    <div class="rep-sum">
      ${rsCell("Trading days", `${s.trading_days} <span class="pos">${s.green_days}▲</span> <span class="neg">${s.red_days}▼</span>`)}
      ${rsCell("Best day", s.best_day ? `${m(s.best_day.pnl)} <span class="mut">${dd(s.best_day.date)}</span>` : "—", s.best_day ? pnlClass(s.best_day.pnl) : "")}
      ${rsCell("Worst day", s.worst_day ? `${m(s.worst_day.pnl)} <span class="mut">${dd(s.worst_day.date)}</span>` : "—", s.worst_day ? pnlClass(s.worst_day.pnl) : "")}
      ${rsCell("Commission", m(s.commission), s.commission < 0 ? "neg" : "mut")}
      ${rsCell("Swap", m(s.swap), pnlClass(s.swap))}
      ${rsCell("Fees", m(s.fees), s.fees < 0 ? "neg" : "mut")}
      ${rsCell("Deposits", m(s.deposits, false), s.deposits ? "pos" : "mut")}
      ${rsCell("Withdrawals", m(s.withdrawals, false), s.withdrawals ? "neg" : "mut")}
    </div>
    ${s.symbols.length ? `<div class="rs-group">By symbol</div>
    <div class="rep-sum">${s.symbols.map((x) => rsCell(esc(x.symbol),
      `${money(x.pnl, { sign: true })} <span class="mut">· ${x.trades} · ${p(x.win_rate)}</span>`, pnlClass(x.pnl))).join("")}</div>` : ""}`;
}

// ---- 3D win-rate chart: day × symbol × win rate, coloured by that day's market move ----
let w3Open = (() => { try { return localStorage.getItem("vd.w3Open") !== "0"; } catch { return true; } })();
let w3Color = (() => { try { return localStorage.getItem("vd.w3Color") || "move"; } catch { return "move"; } })();
let chart3d = null;
let view3d = null;                 // keep the user's rotation/zoom across the 30 s refresh
let echartsP = null;

function loadScript(src) {
  return new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = src; s.onload = res; s.onerror = () => rej(new Error("couldn't load " + src));
    document.head.appendChild(s);
  });
}
function loadECharts() {
  if (window.echarts && window.echarts.graphicGL) return Promise.resolve();
  echartsP ||= loadScript("https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js")
    .then(() => loadScript("https://cdn.jsdelivr.net/npm/echarts-gl@2.0.9/dist/echarts-gl.min.js"))
    .catch((e) => { echartsP = null; throw e; });
  return echartsP;
}

let w3View = (() => { try { return localStorage.getItem("vd.w3View") || "donut"; } catch { return "donut"; } })();
let w3Size = (() => { try { return localStorage.getItem("vd.w3Size") || "trades"; } catch { return "trades"; } })();
let hcChart = null;
let hcP = null;
function loadHighcharts() {
  if (window.Highcharts && window.Highcharts._vd3d) return Promise.resolve();
  hcP ||= loadScript("https://cdn.jsdelivr.net/npm/highcharts@11.4.8/highcharts.js")
    .then(() => loadScript("https://cdn.jsdelivr.net/npm/highcharts@11.4.8/highcharts-3d.js"))
    .then(() => { window.Highcharts._vd3d = true; })
    .catch((e) => { hcP = null; throw e; });
  return hcP;
}
const DONUT_COLORS = ["#3b82f6", "#ef4444", "#f5c542", "#22c55e", "#f97316", "#a78bfa",
  "#2bd0e0", "#fb7185", "#84cc16", "#94a3b8", "#e879f9", "#14b8a6"];

// 3D donut: one slice per symbol (size = trades / lots / |P&L|), hover shows the details
function drawDonut(box, d, fmtD) {
  const by = {};
  for (const c of d.cells) {
    const s = (by[c.symbol] ||= { symbol: c.symbol, trades: 0, wins: 0, pnl: 0, lots: 0, days: [] });
    s.trades += c.trades; s.wins += c.wins; s.pnl += c.pnl; s.lots += c.lots; s.days.push(c);
  }
  const rows = Object.values(by).sort((a, b) => b.trades - a.trades);
  const sizeOf = (s) => (w3Size === "lots" ? s.lots : w3Size === "pnl" ? Math.abs(s.pnl) : s.trades);
  const pctTxt = (v) => (v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%");
  const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
  const data = rows.filter((s) => sizeOf(s) > 0).map((s, i) => {
    const mv = s.days.map((c) => c.move_pct).filter((v) => v != null);
    const rg = s.days.map((c) => c.range_pct).filter((v) => v != null);
    return { name: s.symbol, y: sizeOf(s), color: DONUT_COLORS[i % DONUT_COLORS.length], s,
      wr: (s.wins / s.trades) * 100, avgMove: avg(mv), avgAbsMove: avg(mv.map(Math.abs)), avgRange: avg(rg) };
  });
  if (hcChart) { try { hcChart.destroy(); } catch { /* gone */ } hcChart = null; }
  box.innerHTML = "";
  hcChart = Highcharts.chart(box, {
    chart: { type: "pie", backgroundColor: "#04060d", animation: chartAnim, options3d: { enabled: true, alpha: 52, beta: 0 },
      style: { fontFamily: "inherit" }, spacing: [10, 10, 10, 10] },
    title: { text: null }, credits: { enabled: false }, accessibility: { enabled: false },
    tooltip: {
      useHTML: true, backgroundColor: "#0f1420", borderColor: "#2a3346", style: { color: "#e6ebf5", fontSize: "12px" },
      formatter() {
        const p = this.point, s = p.s;
        const days = s.days.slice().sort((a, b) => b.date.localeCompare(a.date));
        const list = days.slice(0, 7).map((c) =>
          `<tr><td style="color:#9aa4b8;padding-right:8px">${fmtD(c.date)}</td>` +
          `<td style="padding-right:8px">${c.win_rate.toFixed(0)}% <span style="color:#9aa4b8">(${c.wins}/${c.trades})</span></td>` +
          `<td style="padding-right:8px;color:${c.pnl >= 0 ? "#22c55e" : "#f05656"}">${money(c.pnl, { sign: true })}</td>` +
          `<td style="color:${(c.move_pct ?? 0) >= 0 ? "#22c55e" : "#f05656"}">mkt ${pctTxt(c.move_pct)}</td></tr>`).join("");
        return `<div style="min-width:240px"><b style="font-size:13px;color:${p.color}">${esc(s.symbol)}</b>` +
          ` <span style="color:#9aa4b8">· ${p.percentage.toFixed(1)}% of ${w3Size === "pnl" ? "|P&L|" : w3Size}</span><br>` +
          `Win rate <b>${p.wr.toFixed(1)}%</b> (${s.wins}W / ${s.trades - s.wins}L) · ${s.trades} trades · ${num(s.lots)} lots<br>` +
          `P&amp;L <b style="color:${s.pnl >= 0 ? "#22c55e" : "#f05656"}">${money(s.pnl, { sign: true })}</b><br>` +
          `Market on your trading days: avg move <b>${pctTxt(p.avgMove)}</b> · avg |move| <b>${p.avgAbsMove == null ? "—" : p.avgAbsMove.toFixed(2) + "%"}</b>` +
          ` · avg range <b>${p.avgRange == null ? "—" : p.avgRange.toFixed(2) + "%"}</b>` +
          `<table style="margin-top:6px;font-size:11.5px">${list}</table>` +
          (days.length > 7 ? `<span style="color:#9aa4b8;font-size:11px">+ ${days.length - 7} more days</span>` : "") + `</div>`;
      } },
    plotOptions: { series: { animation: chartAnim }, pie: {
      innerSize: "48%", depth: 42, size: "78%", center: ["50%", "48%"], borderWidth: 0,
      allowPointSelect: true, cursor: "pointer", slicedOffset: 14,
      states: { hover: { brightness: 0.12 }, inactive: { opacity: 0.55 } },
      dataLabels: { enabled: true, useHTML: false, distance: 28, connectorColor: "#64748b", connectorWidth: 1,
        style: { color: "#cbd5e1", fontSize: "11px", fontWeight: "600", textOutline: "none" },
        formatter() { return `${this.point.name}<br><span style="color:#9aa4b8;font-weight:400">${this.point.percentage.toFixed(1)}% · WR ${this.point.wr.toFixed(0)}%</span>`; } } } },
    series: [{ name: "Symbols", data }],
  });
  return rows;
}

function dispose3d() {
  if (hcChart) { try { hcChart.destroy(); } catch { /* gone */ } hcChart = null; }
  if (!chart3d) return;
  try {
    const vc = chart3d.getOption()?.grid3D?.[0]?.viewControl;
    if (vc) view3d = { alpha: vc.alpha, beta: vc.beta, distance: vc.distance };
    chart3d.dispose();
  } catch { /* gone */ }
  chart3d = null;
}

async function fillWin3d(el, day) {
  const card = el.querySelector("#rep-w3");
  if (!card || !card.classList.contains("open")) return;
  const box = card.querySelector("#w3-chart");
  const note = card.querySelector(".w3-note");
  let d;
  try {
    [d] = await Promise.all([
      withRetry(() => api.symbolDays(rangeQ(day)),
        (n) => { if (box.isConnected && !chart3d && !hcChart) box.innerHTML = WAIT_MSG(n); }),
      w3View === "donut" ? loadHighcharts() : loadECharts()]);
  } catch (e) { box.innerHTML = `<div class="empty-note">${esc(e.message)}</div>`; return; }
  if (!box.isConnected) return;
  if (!d.cells.length) { dispose3d(); box.innerHTML = `<div class="empty-note">No closed trades in this range.</div>`; return; }
  if (w3View === "donut") {
    const fmtDd = (s) => new Date(s + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" });
    dispose3d();
    const rows = drawDonut(box, d, fmtDd);
    const best = rows.filter((s) => s.trades >= 3).sort((a, b) => b.wins / b.trades - a.wins / a.trades)[0];
    note.innerHTML = `${rows.length} symbols · slice = share of ${w3Size === "pnl" ? "|P&amp;L|" : w3Size}` +
      (best ? ` · best win rate (3+ trades): <b>${esc(best.symbol)}</b> ${((best.wins / best.trades) * 100).toFixed(0)}%` : "") +
      ` · hover a slice for win rate, P&amp;L and the market move on each day · click to pull it out`;
    return;
  }
  const key = w3Color === "move" ? "move_pct" : "range_pct";
  const vals = d.cells.map((c) => c[key]).filter((v) => v != null);
  // scale the colours to the 90th-percentile move so one huge day doesn't wash out the rest
  const abs = vals.map((v) => Math.abs(v)).sort((a, b) => a - b);
  const ext = Math.max(0.3, abs.length ? abs[Math.min(abs.length - 1, Math.floor(abs.length * 0.9))] : 1);
  const fmtD = (s) => new Date(s + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" });
  const data = d.cells.map((c) => ({
    value: [d.days.indexOf(c.date), d.symbols.indexOf(c.symbol), Math.max(c.win_rate, 1.5), c[key] ?? 0],
    cell: c }));
  dispose3d();
  box.innerHTML = "";
  chart3d = echarts.init(box, null, { renderer: "canvas" });
  const axisTxt = { color: "#9aa4b8", fontSize: 11 };
  const axisLine = { lineStyle: { color: "rgba(255,255,255,.25)" } };
  chart3d.setOption({
    backgroundColor: "#04060d", animation: chartAnim,
    tooltip: {
      backgroundColor: "#0f1420", borderColor: "#2a3346", textStyle: { color: "#e6ebf5", fontSize: 12 },
      formatter: (p) => {
        const c = p.data.cell;
        const mv = c.move_pct == null ? "—" : (c.move_pct > 0 ? "+" : "") + c.move_pct.toFixed(2) + "%";
        const rg = c.range_pct == null ? "—" : c.range_pct.toFixed(2) + "%";
        return `<b>${esc(c.symbol)}</b> · ${fmtD(c.date)}<br>` +
          `Win rate <b>${c.win_rate.toFixed(0)}%</b> (${c.wins}W / ${c.trades - c.wins}L)<br>` +
          `P&amp;L <b style="color:${c.pnl >= 0 ? "#22c55e" : "#f05656"}">${money(c.pnl, { sign: true })}</b> · ${num(c.lots)} lots<br>` +
          `Market move open→close <b>${mv}</b><br>Day range high–low <b>${rg}</b>`;
      } },
    visualMap: {
      dimension: 3, min: w3Color === "move" ? -ext : 0, max: ext, calculable: true, precision: 2,
      orient: "vertical", right: 6, top: 10, itemHeight: 120, textStyle: axisTxt,
      text: w3Color === "move" ? ["market up %", "market down %"] : ["wide range %", "quiet"],
      inRange: { color: w3Color === "move"
        ? ["#f05656", "#7a3a46", "#5b6478", "#2f7a5a", "#22c55e"]
        : ["#334155", "#2bd0e0", "#f5c542", "#f97316"] } },
    xAxis3D: { type: "category", name: "Day", data: d.days.map(fmtD), axisLabel: axisTxt, nameTextStyle: axisTxt, axisLine },
    yAxis3D: { type: "category", name: "Symbol", data: d.symbols, axisLabel: axisTxt, nameTextStyle: axisTxt, axisLine },
    zAxis3D: { type: "value", name: "Win %", min: 0, max: 100, axisLabel: axisTxt, nameTextStyle: axisTxt, axisLine },
    grid3D: {
      boxWidth: Math.min(220, 40 + d.days.length * 14), boxDepth: Math.min(140, 30 + d.symbols.length * 18), boxHeight: 70,
      axisPointer: { lineStyle: { color: "#f5c542" } },
      splitLine: { lineStyle: { color: "rgba(255,255,255,.06)" } },
      light: { main: { intensity: 1.15, shadow: true, alpha: 35, beta: 30 }, ambient: { intensity: 0.35 } },
      viewControl: { alpha: 22, beta: 38, distance: 210, ...(view3d || {}), autoRotate: false } },
    series: [{ type: "bar3D", data, shading: "lambert", barSize: Math.max(4, Math.min(14, 120 / Math.max(d.days.length, d.symbols.length))),
      label: { show: false }, emphasis: { label: { show: false }, itemStyle: { color: "#f5c542" } } }],
  });
  const best = d.cells.slice().sort((a, b) => b.win_rate - a.win_rate || b.trades - a.trades)[0];
  note.innerHTML = `${d.cells.length} symbol-days · bar height = win rate, colour = ` +
    (w3Color === "move" ? "how far that symbol moved open→close that day" : "that day's high–low range") +
    ` · best: <b>${esc(best.symbol)}</b> ${fmtD(best.date)} ${best.win_rate.toFixed(0)}% · drag to rotate, scroll to zoom`;
}

async function drawRange(el, q) {
  const box = el.querySelector("#rep-chart");
  const statsEl = el.querySelector("#rep-curve-stats");
  if (!box || !window.LightweightCharts) return;
  let r;
  try { r = await withRetry(() => api.balanceCurve(q), (n) => { if (box.isConnected && !chart) box.innerHTML = WAIT_MSG(n); }); }
  catch (e) { box.innerHTML = `<div class="empty-note">${esc(e.message)}</div>`; return; }
  if (!box.isConnected || viewEl !== el) return;          // view re-rendered meanwhile
  const pts = [], markers = [];
  const push = (time, value) => {
    if (pts.length && time <= pts[pts.length - 1].time) time = pts[pts.length - 1].time + 1;
    pts.push({ time, value });
    return time;
  };
  // All: start where the account's history starts, not with a flat line 400 days back
  push(range === "All" && r.points.length ? r.points[0].time - 60 : r.from, r.start);
  const flowCount = r.points.filter((p) => p.flow != null).length;
  let flowSum = 0;
  const adj = [{ value: r.start }];                       // P&L-only path, for a drawdown that ignores deposits
  for (const p of r.points) {
    const t = push(p.time, p.value);
    if (p.flow != null) {
      flowSum += p.flow;
      markers.push({ time: t, position: p.flow > 0 ? "belowBar" : "aboveBar",
        color: p.flow > 0 ? "#22c55e" : "#f97316", shape: p.flow > 0 ? "arrowUp" : "arrowDown",
        // many transfers: arrows only (labels pile up unreadably)
        text: flowCount > 8 ? "" : `${p.kind || (p.flow > 0 ? "deposit" : "withdrawal")} ${money(Math.abs(p.flow))}` });
    }
    if (p.archived != null) {      // the broker's one-line summary of trades it archived
      markers.push({ time: t, position: p.archived >= 0 ? "belowBar" : "aboveBar", color: "#a78bfa",
        shape: "square", text: `archived trades ${money(p.archived, { sign: true })}` });
    }
    adj.push({ value: p.value - flowSum });
  }
  push(r.to, r.end);
  if (chart) { try { chart.remove(); } catch { /* gone */ } chart = null; }
  chart = LightweightCharts.createChart(box, CHART_OPTS((r.to - r.from) <= 31 * 86400));
  const real = addBalanceSeries();
  realSeries = real;
  bindTargetDrag(box);
  real.setData(pts);
  if (markers.length) real.setMarkers(markers);
  real.createPriceLine({ price: r.start, color: "#8892a6", lineWidth: 1, lineStyle: 2,
    axisLabelVisible: true, title: "start" });
  chart.timeScale().fitContent();
  updateTargetLine();
  const cs = curveStats(adj);
  // return on the money that was in play: start balance + deposits made during the range
  const deposited = r.points.reduce((s, p) => s + (p.flow > 0 ? p.flow : 0), 0);
  const base = r.start + deposited;
  const pct = base >= 1 ? (r.trade_pnl / base) * 100 : null;
  if (statsEl) statsEl.innerHTML =
    `${range === "Dates" ? "Range" : range} P&amp;L <span class="${pnlClass(r.trade_pnl)}">${money(r.trade_pnl, { sign: true })}` +
    `${pct != null ? ` (${fmtPct(pct)})` : ""}</span> · max drawdown <span class="neg">${money(cs.dd)}</span>` +
    ` · ${money(r.start)} → ${money(r.end)}` +
    (Math.abs(flowSum) >= 0.01 ? ` · deposits/withdrawals ${money(flowSum, { sign: true })}` : "") +
    (r.archived_pnl ? ` · <span title="Trades the broker archived: only their net result is kept">incl. archived trades ` +
      `<span class="${pnlClass(r.archived_pnl)}">${money(r.archived_pnl, { sign: true })}</span></span>` : "") +
    (r.points.length ? "" : " · no trades in this range");
}

const fmtPips = (v) => (v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + v.toFixed(1));
const fmtPct = (v) => (v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%");
const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], {
  hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

function symbolStats(closes, openBal) {
  const by = {};
  for (const c of closes) {
    const s = (by[c.symbol] ||= { symbol: c.symbol, trades: [], pnl: 0, lots: 0,
      wins: 0, pips: 0, mfe: 0, maxMaePips: 0, maxMaeUsd: 0 });
    s.trades.push(c);
    s.pnl += c.pnl; s.lots += c.volume;
    if (c.pnl > 0) s.wins++;
    s.pips += c.net_pips || 0;
    s.mfe += c.mfe_pips || 0;
    s.maxMaePips = Math.max(s.maxMaePips, c.mae_pips || 0);
    s.maxMaeUsd = Math.min(s.maxMaeUsd, c.mae_usd || 0);
  }
  return Object.values(by).map((s) => ({
    ...s,
    pct: openBal > 0 ? (s.pnl / openBal) * 100 : null,
    winRate: (s.wins / s.trades.length) * 100,
    capture: s.mfe > 0 ? (s.pips / s.mfe) * 100 : null,
  })).sort((a, b) => b.pnl - a.pnl);
}

async function curvePoints(day, openBal) {
  // Realized curve: day-open balance + running total at each close.
  const cl = day.closes.slice().sort((a, b) => a.time - b.time);
  const pts = [];
  const push = (time, value) => {
    if (pts.length && time <= pts[pts.length - 1].time) time = pts[pts.length - 1].time + 1;
    pts.push({ time, value: Math.round(value * 100) / 100 });
  };
  const t0 = Math.min(...cl.map((c) => c.entry_time || c.time), cl[0].time) - 60;
  push(t0, openBal);
  let run = openBal;
  for (const c of cl) { run += c.pnl; push(c.time, run); }

  // True equity (includes floating P&L) from the 48h snapshot log, when the
  // day is still inside it. Snapshots carry real epoch; deals are broker-stamped.
  let eq = [];
  try {
    let off = 3;
    try {
      const r = await api.candles(cl[0].symbol, "M5", 10);
      if (r.clock && r.clock.server_offset_h != null) off = r.clock.server_offset_h;
    } catch { /* keep default */ }
    const s = (await api.snapshots(48)).snapshots || [];
    const lo = t0, hi = cl[cl.length - 1].time + 3600 * 24;
    let last = 0;
    for (const x of s) {
      const t = Math.round(x.ts + off * 3600);
      // the log also holds earlier balances from before an account reset
      if (t < lo || t > hi || t < last + 30 || x.equity < openBal * 0.3) continue;
      last = t;
      eq.push({ time: t, value: x.equity });
    }
  } catch { /* no snapshots: realized curve only */ }
  return { realized: pts, equity: eq };
}

function curveStats(pts) {
  let peak = pts[0].value, dd = 0, lo = pts[0].value, hi = pts[0].value;
  for (const p of pts) {
    peak = Math.max(peak, p.value);
    dd = Math.min(dd, p.value - peak);
    lo = Math.min(lo, p.value); hi = Math.max(hi, p.value);
  }
  return { start: pts[0].value, end: pts[pts.length - 1].value, hi, lo, dd };
}

// ---- profit target: close everything when equity / floating P&L hits $X ------
let targetCfg = null;

function targetCard() {
  const t = targetCfg || { enabled: false, mode: "equity", value: 0 };
  const done = !t.enabled && t.fired_at;
  const eq = state.live?.account?.equity;
  return `<div class="card" data-target-card>
    <div class="card-title">Profit target
      <span class="target-state ${t.enabled ? "on" : ""}" data-t-state style="text-transform:none;letter-spacing:0">
        ${t.enabled ? "ARMED — closes everything automatically"
          : done ? "last fired " + new Date(t.fired_at * 1000).toLocaleString() : "not armed"}</span></div>
    <div class="target-bar" style="margin:0">
      <span class="mut">🎯 Close all trades when</span>
      <select data-t-mode>
        <option value="equity" ${t.mode === "equity" ? "selected" : ""}>equity</option>
        <option value="floating" ${t.mode === "floating" ? "selected" : ""}>floating P&amp;L</option>
      </select>
      <span class="mut">reaches $</span>
      <input type="number" step="any" min="0" data-t-val value="${t.value || ""}" placeholder="1700">
      <button class="btn sm ${t.enabled ? "danger-ghost" : "ok-ghost"}" data-t-toggle="1">
        ${t.enabled ? "Disarm" : "Arm target"}</button>
      <span class="mut" style="font-size:11px">now: equity ${eq != null ? money(eq) : "—"}
        · changes save when you press Enter or click away${t.enabled ? "" : "; Arm to activate"}</span>
    </div>
  </div>`;
}

function readTarget(card) {
  return {
    mode: card.querySelector("[data-t-mode]").value,
    value: parseFloat(card.querySelector("[data-t-val]").value),
  };
}

function checkTarget({ mode, value }) {
  const eq = state.live?.account?.equity;
  if (!(value > 0)) return "Enter a target amount first";
  // an equity target at/below current equity would close any new trade at once
  if (mode === "equity" && eq != null && value <= eq)
    return `Equity is already $${eq.toFixed(2)} — set the target above it`;
  return null;
}

async function toggleTarget(card) {
  const on = !(targetCfg && targetCfg.enabled);
  const t = readTarget(card);
  if (on) {
    const bad = checkTarget(t);
    if (bad) { toast(bad, "warn"); return; }
    if (!confirm(`Arm: when ${t.mode === "equity" ? "equity" : "floating P&L"} reaches $${t.value}, ` +
        `EVERY open trade will be closed automatically. Continue?`)) return;
  }
  try {
    const m = await api.saveSettings({ profit_target: { enabled: on, ...t, fired_at: null } });
    targetCfg = m.profit_target;
    card.outerHTML = targetCard();
    updateTargetLine();
  } catch (e) { toast(e.message, "error"); }
}

// Change amount / mode while armed: saved live, stays armed.
async function editTarget(card) {
  if (!targetCfg?.enabled) return;
  const t = readTarget(card);
  const bad = checkTarget(t);
  if (bad) { toast(bad, "warn"); return; }
  try {
    const m = await api.saveSettings({ profit_target: t });
    targetCfg = m.profit_target;
    updateTargetLine();
    toast(`Target updated: ${t.mode} $${t.value}`, "ok");
  } catch (e) { toast(e.message, "error"); }
}

function bindTarget(el) {
  if (el.dataset.tBound) return;
  el.dataset.tBound = "1";
  el.addEventListener("click", (e) => {
    const b = e.target.closest("[data-t-toggle]");
    if (b) toggleTarget(b.closest("[data-target-card]"));
  });
  el.addEventListener("change", (e) => {
    if (e.target.closest("[data-t-mode],[data-t-val]"))
      editTarget(e.target.closest("[data-target-card]"));
  });
}

// Draw the armed target on the equity curve. A floating-P&L target is drawn at
// balance + target, which is where equity sits when floating P&L reaches it.
function updateTargetLine() {
  if (!realSeries) return;
  if (targetLine) { try { realSeries.removePriceLine(targetLine); } catch {} targetLine = null; }
  targetPrice = null;
  const t = targetCfg;
  if (t && t.enabled && t.value > 0) {
    const bal = state.live?.account?.balance;
    targetPrice = t.mode === "equity" ? t.value : (bal != null ? bal + t.value : null);
    if (targetPrice != null) {
      targetLine = realSeries.createPriceLine({
        price: targetPrice, color: "#f5c542", lineWidth: 2, lineStyle: 0,
        axisLabelVisible: true,
        title: t.mode === "equity" ? "TARGET" : `TARGET (+$${t.value} floating)` });
    }
  }
  chart?.priceScale("right").applyOptions({ autoScale: true });   // refit so the line is in view
}

// Drag the TARGET line on the chart to change the target. lightweight-charts has
// no draggable price lines, so grab it ourselves: mousedown within a few px of
// the line starts a drag, release saves the new value.
function bindTargetDrag(box) {
  const GRAB = 7;
  const lineY = () => (targetLine && targetPrice != null && realSeries)
    ? realSeries.priceToCoordinate(targetPrice) : null;
  const yOf = (e) => e.clientY - box.getBoundingClientRect().top;
  let drag = null;

  box.addEventListener("mousemove", (e) => {
    if (drag) return;
    const ly = lineY();
    box.style.cursor = ly != null && Math.abs(yOf(e) - ly) <= GRAB ? "ns-resize" : "";
  });

  box.addEventListener("mousedown", (e) => {
    const ly = lineY();
    if (ly == null || Math.abs(yOf(e) - ly) > GRAB) return;
    e.preventDefault(); e.stopPropagation();
    drag = { price: targetPrice };
    chart.applyOptions({ handleScroll: false, handleScale: false });
    const move = (ev) => {
      const h = box.clientHeight;
      const y = Math.min(Math.max(yOf(ev), 0), h);
      const price = realSeries.coordinateToPrice(y);
      if (price == null) return;
      drag.price = price;
      targetLine.applyOptions({ price });
    };
    const up = async () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      chart.applyOptions({ handleScroll: true, handleScale: true });
      const price = drag.price; drag = null;
      const t = targetCfg;
      const bal = state.live?.account?.balance;
      const value = Math.round(t.mode === "equity" ? price : price - (bal || 0));
      const bad = checkTarget({ mode: t.mode, value });
      if (bad) { toast(bad, "warn"); updateTargetLine(); return; }   // snap back
      try {
        const m = await api.saveSettings({ profit_target: { mode: t.mode, value } });
        targetCfg = m.profit_target;
        const inp = viewEl?.querySelector("[data-t-val]");
        if (inp) inp.value = value;
        toast(`Target moved to ${t.mode} $${value}`, "ok");
      } catch (err) { toast(err.message, "error"); }
      updateTargetLine();
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  }, true);   // capture: beat the chart's own pan handler
}

function kpi(label, html, sub = "") {
  return `<div class="stat"><div class="stat-label">${label}</div>
    <div class="stat-value">${html}</div>${sub ? `<div class="stat-sub">${sub}</div>` : ""}</div>`;
}

// ---- your setup tags ----
let tagNames = [];               // every tag in use, most used first (the picker's suggestions)
let bdCtx = null;                // what the breakdown cards were last drawn from
const posOf = (c) => c.position_id || c.ticket;
function tagCell(c) {
  return c.tag
    ? `<button type="button" class="tag-chip" data-tag-pos="${posOf(c)}" title="Click to change">${esc(c.tag)}</button>`
    : `<button type="button" class="tag-chip empty" data-tag-pos="${posOf(c)}" title="Name the setup this trade was">+ tag</button>`;
}
// the setup a bot named in its order comment ("GSP9 CME reclaim"), read off the opening deal
const setupChip = (c) => (c.setup ? `<span class="setup-chip" title="The bot's own setup name (its order comment)">${esc(c.setup)}</span>` : "");
function openTagEditor(btn) {
  const pos = Number(btn.dataset.tagPos);
  const cur = btn.classList.contains("empty") ? "" : btn.textContent;
  const wrap = document.createElement("span");
  wrap.className = "tag-edit";
  wrap.innerHTML = `<input class="tag-input" list="tag-names" maxlength="40" placeholder="e.g. London sweep"
      value="${esc(cur)}"><datalist id="tag-names">${tagNames.map((t) => `<option value="${esc(t)}">`).join("")}</datalist>`;
  btn.replaceWith(wrap);
  const inp = wrap.querySelector("input");
  inp.focus(); inp.select();
  let done = false;
  const finish = async (save) => {
    if (done) return; done = true;
    const tag = inp.value.trim();
    if (save && tag !== cur) {
      try { await api.tradeTag(pos, tag); }
      catch (e) { toast(`Couldn't save the tag: ${e.message}`, "error"); save = false; }
    }
    const val = save ? tag : cur;
    for (const d of bdCtx?.days || []) for (const c of d.closes) if (posOf(c) === pos) c.tag = val || null;
    if (save && val && !tagNames.includes(val)) tagNames.push(val);
    // every row of the same position (partial closes) shows the same chip
    const host = viewEl || document;
    wrap.outerHTML = tagCell({ position_id: pos, tag: val || null });
    host.querySelectorAll(`[data-tag-pos="${pos}"]`).forEach((b) => { b.outerHTML = tagCell({ position_id: pos, tag: val || null }); });
    if (bdCtx && viewEl) fillBreakdown(viewEl, bdCtx);
  };
  inp.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    if (e.key === "Escape") finish(false);
  };
  inp.onblur = () => finish(true);
}

function symbolBlock(s) {
  return `
  <div class="journal-day rep-sym">
    <div class="journal-day-head" data-sym="${esc(s.symbol)}">
      <span><b>${esc(s.symbol)}</b>
        <span class="mut" style="font-weight:400"> · ${s.trades.length} trade${s.trades.length > 1 ? "s" : ""}
        · ${s.wins}W/${s.trades.length - s.wins}L · ${num(s.lots)} lots</span></span>
      <span>
        <b class="num ${pnlClass(s.pnl)}">${money(s.pnl, { sign: true })}</b>
        ${s.pct == null ? "" : `<span class="num ${pnlClass(s.pnl)}"> (${fmtPct(s.pct)})</span>`}
      </span>
    </div>
    <div class="rep-sum">
      <div><span class="mut">Pips/points kept</span><b class="mono ${pnlClass(s.pips)}">${fmtPips(s.pips)}</b></div>
      <div><span class="mut">Peak available</span><b class="mono pos">+${num(s.mfe, 1)}</b></div>
      <div><span class="mut">Captured</span><b class="mono">${s.capture === null ? "—" : s.capture.toFixed(0) + "%"}</b></div>
      <div><span class="mut">Worst heat (pips)</span><b class="mono ${s.maxMaePips ? "neg" : "mut"}">${s.maxMaePips ? "-" + s.maxMaePips : "0"}</b></div>
      <div><span class="mut">Worst heat ($)</span><b class="mono ${s.maxMaeUsd < -0.005 ? "neg" : "mut"}">${money(s.maxMaeUsd)}</b></div>
      <div><span class="mut">Win rate</span><b class="mono">${s.winRate.toFixed(0)}%</b></div>
    </div>
    <div class="journal-day-body ${openSyms.has(s.symbol) ? "" : "hidden"}"><div class="table-wrap"><table>
      <thead><tr><th>Closed</th><th>Side</th><th>Lots</th><th>Entry</th><th>Close</th>
        <th title="Net pips/points the trade kept, entry → close">Kept</th>
        <th title="Best the trade reached in your favour">Peak ▲</th>
        <th title="Worst it went against you before closing">Max loss</th>
        <th>Max loss $</th>
        <th title="Kept ÷ peak — how much of the best move you banked">Captured</th>
        <th>P&amp;L</th><th>% bal</th><th title="What ended the trade">Closed by</th><th>Source</th>
        <th title="The bot's setup (its order comment) and your own tag for this trade. Click the tag to set or change it">Setup</th></tr></thead>
      <tbody>${s.trades.slice().sort((a, b) => a.time - b.time).map((c) => {
        const src = sourceOf(c.magic);
        const cb = closedBy(c);
        const cap = c.mfe_pips > 0 && c.net_pips != null ? (c.net_pips / c.mfe_pips) * 100 : null;
        return `<tr>
          <td class="mut">${symMulti ? new Date(c.time * 1000).toLocaleDateString([], { timeZone: "UTC", month: "short", day: "numeric" }) + " " : ""}${hhmm(c.time)}</td>
          <td>${c.side ? `<span class="side-badge ${c.side}">${c.side}</span>` : ""}</td>
          <td class="mono">${num(c.volume)}</td>
          <td class="mono">${c.entry_price ?? "—"}</td>
          <td class="mono">${c.price}</td>
          <td class="mono ${pnlClass(c.net_pips)}"><b>${fmtPips(c.net_pips)}</b></td>
          <td class="mono pos">${c.mfe_pips == null ? "—" : "+" + c.mfe_pips}</td>
          <td class="mono ${c.mae_pips ? "neg" : "mut"}">${c.mae_pips == null ? "—" : (c.mae_pips > 0 ? "-" : "") + c.mae_pips}</td>
          <td class="mono ${c.mae_usd < -0.005 ? "neg" : "mut"}">${c.mae_usd == null ? "—" : money(c.mae_usd)}</td>
          <td class="mono">${cap === null ? "—" : cap.toFixed(0) + "%"}</td>
          <td class="mono ${pnlClass(c.pnl)}"><b>${money(c.pnl, { sign: true })}</b></td>
          <td class="mono ${pnlClass(c.pnl)}">${c._pct === null ? "—" : fmtPct(c._pct)}</td>
          <td><span class="src-badge ${cb.cls}" title="${esc(cb.tip)}">${esc(cb.label)}</span></td>
          <td><span class="src-badge ${src.cls}">${esc(src.label)}</span></td>
          <td class="setup-td">${setupChip(c)}${tagCell(c)}</td></tr>`;
      }).join("")}</tbody></table></div></div>
  </div>`;
}

// fingerprint of the closed-trade history: the report only rebuilds when this changes
let lastSig = null;
let quiet = false;               // true while an auto-refresh rebuilds
let chartAnim = true;            // charts play their intro animation only on a rebuild you asked for
const sigOf = (data) => (data.days || []).map((d) => `${d.date}:${d.trades}:${d.pnl}`).join("|");

export async function render(el) {
  teardown();
  viewEl = el;
  chartAnim = !quiet;
  // Every 30 s: look for new closed trades. Nothing new -> just tick the clock (charts,
  // hover and scroll stay put). Something new -> rebuild, without the intro animation.
  timer = setInterval(async () => {
    if (!viewEl || document.hidden) return;
    const v = viewEl;
    const card = v.querySelector("[data-target-card]");
    if (card && card.contains(document.activeElement)) return;   // user is typing
    if (document.activeElement?.classList.contains("tag-input")) return;   // naming a setup
    if (v.querySelector("#rep-chart:hover, #w3-chart:hover")) return;   // user is reading a chart
    let j;
    try { j = await api.journal(); } catch { return; }
    if (viewEl !== v) return;
    const stamp = v.querySelector("#rep-stamp");
    if (stamp) stamp.textContent = new Date().toLocaleTimeString();
    if (sigOf(j) === lastSig) return;
    quiet = true;
    try { await render(v); } finally { quiet = false; }
  }, 30000);
  let data;
  try { targetCfg = (await api.settings()).profit_target || targetCfg; } catch { /* keep last */ }
  try { data = await withRetry(() => api.journal(), (n) => { if (viewEl === el && !el.children.length) el.innerHTML = WAIT_MSG(n); }); }
  catch (e) { el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`; return; }
  lastSig = sigOf(data);
  const days = data.days;
  if (!days.length) {
    bindTarget(el);
    el.innerHTML = targetCard() + `<div class="card"><div class="empty-note">No closed trades yet.</div></div>`;
    return;
  }
  if (!selected || !days.some((d) => d.date === selected) || range === "Today") selected = days[0].date;
  const idx = days.findIndex((d) => d.date === selected);
  const day = days[idx];

  // Day-open balance, backed out of today's balance. Ignores deposits and
  // withdrawals, so it is an estimate -- labelled as such below.
  const bal = state.live?.account?.balance;
  const after = days.filter((d) => d.date >= selected).reduce((s, d) => s + d.pnl, 0);
  const openBal = bal != null ? bal - after : null;
  for (const c of day.closes) c._pct = openBal > 0 ? (c.pnl / openBal) * 100 : null;

  let symCloses = day.closes, symNote = "";
  if (symScope !== "day") {
    let pool = days;
    if (symScope === "all") {
      try { pool = await symAllDays(); } catch { symNote = " (couldn't load full history, showing the last 30 trading days)"; }
    }
    const cut = symScope === "1w" ? isoDaysAgo(7) : symScope === "30d" ? isoDaysAgo(30) : "";
    const inScope = pool.filter((d) => !cut || d.date >= cut);
    symCloses = inScope.flatMap((d) => d.closes);
    symNote = `${inScope.length} trading day${inScope.length === 1 ? "" : "s"}` + symNote;
  }
  symMulti = symScope !== "day";
  const syms = symbolStats(symCloses, symScope === "day" ? openBal : null);
  const wins = day.closes.filter((c) => c.pnl > 0).length;
  const pips = day.closes.reduce((s, c) => s + (c.net_pips || 0), 0);
  const mfe = day.closes.reduce((s, c) => s + (c.mfe_pips || 0), 0);
  const heat = Math.min(0, ...day.closes.map((c) => c.mae_usd || 0));
  const dayPct = openBal > 0 ? (day.pnl / openBal) * 100 : null;
  const dayKpis = `
      ${kpi("Day P&L", `<span class="${pnlClass(day.pnl)}">${money(day.pnl, { sign: true })}</span>`,
            `<span class="${pnlClass(dayPct)}">${fmtPct(dayPct)}</span> of open balance${openBal != null ? " " + money(openBal) : ""}*`)}
      ${kpi("Trades", `${day.trades}`, `${wins}W / ${day.closes.length - wins}L · ${day.closes.length ? ((wins / day.closes.length) * 100).toFixed(0) : 0}% win · ${num(day.lots)} lots`)}
      ${kpi("Pips/points kept", `<span class="${pnlClass(pips)}">${fmtPips(pips)}</span>`,
            `of +${num(mfe, 1)} available${mfe > 0 ? " · " + ((pips / mfe) * 100).toFixed(0) + "% captured" : ""}`)}
      ${kpi("Deepest heat", `<span class="${heat < -0.005 ? "neg" : "mut"}">${money(heat)}</span>`, "worst single trade underwater")}`;

  bindTarget(el);
  el.innerHTML = `
  <div class="card">
    <div class="card-title"><span>Equity curve
        <span class="eq-range" role="group" aria-label="Range">${Object.keys(RANGES).map((k) =>
          `<button type="button" class="${k === range ? "on" : ""}" data-range="${k}"
            title="${{ Today: "Today only", "1D": "The day picked in the Daily report", Dates: "Pick a from / to date" }[k] || ""}">${k === "Dates" ? "📅 Dates" : k}</button>`).join("")}</span>
        ${range === "Dates" ? `<span class="eq-dates" style="text-transform:none;letter-spacing:0;margin-left:8px">
          <input type="date" id="eq-from" value="${dFrom}" max="${todayIso()}"> → <input type="date" id="eq-to" value="${dTo}" max="${todayIso()}">
          <button type="button" class="btn sm" id="eq-apply">Show</button></span>` : ""}</span>
      <span id="rep-curve-stats" class="mut" style="text-transform:none;letter-spacing:0;font-size:12px"></span></div>
    <div id="rep-chart" style="height:260px;border-radius:8px;overflow:hidden;background:#04060d"></div>
    <div class="mut" style="font-size:11px;margin-top:6px">${isDay() ? `
      <span style="color:#2bd0e0">━</span> realized balance (steps at each close)
      &nbsp; <span style="color:#f5c542">━</span> live equity incl. floating (when the day is in the 48h log)` : `
      <span style="color:#2bd0e0">━</span> account balance · ${rangeLabel(selected)} (steps at each close)
      &nbsp; <span style="color:#22c55e">▲</span>/<span style="color:#f97316">▼</span> deposit / withdrawal / broker adjustment
      &nbsp; drawdown ignores deposits/withdrawals`}
      &nbsp; <b style="color:#f5c542">TARGET</b> line: drag it up/down to change the target</div>
  </div>

  <div class="card rs-card ${rsOpen ? "open" : ""}" id="rep-rs">
    <div class="card-title rs-head" data-rs-toggle title="Show / hide the statistics">
      <span><span class="rs-caret">▸</span> Account statistics · ${rangeLabel(selected)}</span>
      <span class="rs-sum mut" style="text-transform:none;letter-spacing:0;font-size:12px">loading…</span></div>
    <div class="rs-body"><div class="empty-note">Loading…</div></div>
  </div>


  ${targetCard()}
  <div class="card">
    <div class="card-title">Daily report
      <span style="text-transform:none;letter-spacing:0">
        <button class="btn sm ghost" id="rep-update" title="Reload the report now">↻ Update</button>
        <span class="mut" id="rep-stamp" style="margin:0 8px">${new Date().toLocaleTimeString()}</span>
        <button class="btn sm ghost" data-nav="1" ${idx >= days.length - 1 ? "disabled" : ""}>◀</button>
        <select id="rep-day" style="margin:0 6px">
          ${days.map((d) => `<option value="${d.date}" ${d.date === selected ? "selected" : ""}>
            ${new Date(d.date + "T00:00:00").toLocaleDateString([], { weekday: "short", month: "short", day: "numeric", year: "numeric" })}
            · ${money(d.pnl, { sign: true })}</option>`).join("")}
        </select>
        <button class="btn sm ghost" data-nav="-1" ${idx <= 0 ? "disabled" : ""}>▶</button>
        <button class="btn sm ${allDaysOpen ? "" : "ghost"}" id="rep-alldays" style="margin-left:8px"
          title="List every trading day in one table">📋 All days</button>
      </span>
    </div>
    <div class="grid stats-grid" id="rep-kpis">${allDaysOpen ? allKpisHtml(days) : dayKpis}</div>
    <div class="mut" id="rep-kpi-note" style="font-size:11px;margin-top:6px">${allDaysOpen ? ALL_NOTE : DAY_NOTE}</div>
    <div id="rep-alldays-box" class="ad-box" ${allDaysOpen ? "" : "hidden"}></div>
  </div>

  ${perfHtml()}

  ${breakdownHtml()}

  <div class="card rs-card ${w3Open ? "open" : ""}" id="rep-w3">
    <div class="card-title rs-head" data-w3-toggle title="Show / hide the 3D chart">
      <span><span class="rs-caret">▸</span> Win rate 3D · by symbol</span>
      <span class="w3-mode" style="text-transform:none;letter-spacing:0">
        <select data-w3-view title="Chart type">
          <option value="donut" ${w3View === "donut" ? "selected" : ""}>3D donut</option>
          <option value="bars" ${w3View === "bars" ? "selected" : ""}>3D bars (symbol × day)</option>
        </select>
        <span ${w3View === "donut" ? "" : "hidden"}>slice by
        <select data-w3-size>
          <option value="trades" ${w3Size === "trades" ? "selected" : ""}>trades</option>
          <option value="lots" ${w3Size === "lots" ? "selected" : ""}>lots</option>
          <option value="pnl" ${w3Size === "pnl" ? "selected" : ""}>|P&amp;L|</option>
        </select></span>
        <span ${w3View === "bars" ? "" : "hidden"}>colour by
        <select data-w3-color>
          <option value="move" ${w3Color === "move" ? "selected" : ""}>market move % (open→close)</option>
          <option value="range" ${w3Color === "range" ? "selected" : ""}>day range % (high–low)</option>
        </select></span></span></div>
    <div class="rs-body">
      <div id="w3-chart" style="height:440px;border-radius:8px;overflow:hidden;background:#04060d">
        <div class="empty-note">Loading 3D chart…</div></div>
      <div class="mut w3-note" style="font-size:11px;margin-top:6px"></div>
    </div>
  </div>

  <div class="card"><div class="card-title"><span>By symbol
      <span class="mut" style="text-transform:none;letter-spacing:0;font-size:12px">${symScope === "day"
        ? "· " + new Date(day.date + "T00:00:00").toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })
        : "· " + esc(symNote)}</span></span>
      <span class="eq-range" role="group" aria-label="By symbol period">${Object.entries(SYM_SCOPES).map(([k, lbl]) =>
        `<button type="button" class="${k === symScope ? "on" : ""}" data-sym-scope="${k}">${lbl}</button>`).join("")}</span></div>
    ${syms.length ? syms.map(symbolBlock).join("") : `<div class="empty-note">No closed trades in this period.</div>`}
  </div>`;

  el.querySelector("#rep-update").onclick = () => render(el);
  el.querySelectorAll("[data-range]").forEach((b) => b.onclick = () => {
    range = b.dataset.range;
    lsSet("vd.eqRange", range);
    if (range === "Today") selected = days[0].date;
    if (range === "Dates" && !dFrom) {        // start on the last 30 days; change the dates and press Show
      dTo = todayIso(); dFrom = isoDaysAgo(30);
    }
    render(el);
  });
  const ap = el.querySelector("#eq-apply");
  if (ap) ap.onclick = () => {
    const f = el.querySelector("#eq-from").value, t = el.querySelector("#eq-to").value;
    if (!f) { toast("Pick a 'from' date", "err"); return; }
    if (t && t < f) { toast("The 'to' date is before the 'from' date", "err"); return; }
    dFrom = f; dTo = t; lsSet("vd.eqFrom", f); lsSet("vd.eqTo", t);
    render(el);
  };
  // picking one day leaves "All days" (the cards above then show that day again)
  const leaveAllDays = () => {
    if (!allDaysOpen) return;
    allDaysOpen = false;
    try { localStorage.setItem("vd.allDays", "0"); } catch { /* private mode */ }
  };
  el.querySelector("#rep-day").onchange = (e) => {
    selected = e.target.value;
    leaveAllDays();
    if (range === "Today") { range = "1D"; lsSet("vd.eqRange", range); }   // picking another day leaves Today
    render(el);
  };
  el.querySelectorAll("[data-nav]").forEach((b) => b.onclick = () => {
    const n = days[idx + Number(b.dataset.nav) * -1];
    if (n) { selected = n.date; leaveAllDays(); if (range === "Today") { range = "1D"; lsSet("vd.eqRange", range); } render(el); }
  });
  el.querySelectorAll("[data-sym-scope]").forEach((b) => b.onclick = () => {
    symScope = b.dataset.symScope;
    try { localStorage.setItem("vd.symScope", symScope); } catch { /* private mode */ }
    render(el);
  });
  el.querySelectorAll("[data-sym]").forEach((h) =>
    h.onclick = () => {
      const open = !h.parentElement.querySelector(".journal-day-body").classList.toggle("hidden");
      if (open) openSyms.add(h.dataset.sym); else openSyms.delete(h.dataset.sym);
    });

  el.querySelector("[data-rs-toggle]").onclick = () => {
    rsOpen = el.querySelector("#rep-rs").classList.toggle("open");
    try { localStorage.setItem("vd.rsOpen", rsOpen ? "1" : "0"); } catch { /* private mode */ }
  };
  fillRangeStats(el, selected);
  bdCtx = { day, days, offH: data.server_offset_h };
  fillBreakdown(el, bdCtx);
  fillPerf(el, bdCtx);
  const pickDay = (date) => {
    selected = date;
    leaveAllDays();
    if (range === "Today") { range = "1D"; lsSet("vd.eqRange", range); }
    render(el).then(() => el.querySelector("#rep-day")?.closest(".card")?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };
  el.querySelector("#rep-alldays").onclick = (e) => {
    allDaysOpen = !allDaysOpen;
    try { localStorage.setItem("vd.allDays", allDaysOpen ? "1" : "0"); } catch { /* private mode */ }
    e.currentTarget.classList.toggle("ghost", !allDaysOpen);
    fillAllDays(el, days, pickDay, dayKpis);
  };
  fillAllDays(el, days, pickDay, dayKpis);
  api.tradeTags().then((r) => { tagNames = r.tags || []; }).catch(() => {});
  if (!el._tagBound) {           // render() runs again on the same element: bind once
    el._tagBound = true;
    el.addEventListener("click", (e) => {
      const b = e.target.closest("[data-tag-pos]");
      if (b) { e.stopPropagation(); openTagEditor(b); }
    });
  }
  fillMarketMove(el, day);
  el.querySelector("[data-w3-toggle]").onclick = (e) => {
    if (e.target.closest(".w3-mode")) return;                   // using one of the drop-downs
    w3Open = el.querySelector("#rep-w3").classList.toggle("open");
    try { localStorage.setItem("vd.w3Open", w3Open ? "1" : "0"); } catch { /* private mode */ }
    if (w3Open) fillWin3d(el, selected); else dispose3d();
  };
  el.querySelector("[data-w3-view]").onchange = (e) => {
    w3View = e.target.value;
    try { localStorage.setItem("vd.w3View", w3View); } catch { /* private mode */ }
    const [sz, col] = el.querySelectorAll("#rep-w3 .w3-mode > span");
    sz.hidden = w3View !== "donut"; col.hidden = w3View !== "bars";
    dispose3d();
    fillWin3d(el, selected);
  };
  el.querySelector("[data-w3-size]").onchange = (e) => {
    w3Size = e.target.value;
    try { localStorage.setItem("vd.w3Size", w3Size); } catch { /* private mode */ }
    fillWin3d(el, selected);
  };
  el.querySelector("[data-w3-color]").onchange = (e) => {
    w3Color = e.target.value;
    try { localStorage.setItem("vd.w3Color", w3Color); } catch { /* private mode */ }
    fillWin3d(el, selected);
  };
  fillWin3d(el, selected);
  if (!isDay()) { await drawRange(el, rangeQ(selected)); return; }
  if (openBal != null && window.LightweightCharts && day.closes.length) {
    const { realized, equity } = await curvePoints(day, openBal);
    const box = el.querySelector("#rep-chart");
    if (!box) return;
    chart = LightweightCharts.createChart(box, CHART_OPTS(true));
    if (equity.length > 1) {
      chart.addLineSeries({ color: "#f5c542", lineWidth: 1, priceLineVisible: false,
        lastValueVisible: false }).setData(equity);
    }
    const real = addBalanceSeries();
    realSeries = real;
    bindTargetDrag(box);
    real.setData(realized);
    real.createPriceLine({ price: openBal, color: "#8892a6", lineWidth: 1, lineStyle: 2,
      axisLabelVisible: true, title: "open" });
    chart.timeScale().fitContent();
    updateTargetLine();
    const cs = curveStats(realized);
    el.querySelector("#rep-curve-stats").innerHTML =
      `peak ${money(cs.hi)} · low ${money(cs.lo)} · max drawdown ` +
      `<span class="neg">${money(cs.dd)}</span> · end ${money(cs.end)}`;
  } else if (openBal == null) {
    el.querySelector("#rep-chart").innerHTML =
      `<div class="empty-note">Waiting for the live account balance…</div>`;
  }
}

export function teardown() {
  clearInterval(timer); timer = null; viewEl = null;
  dispose3d();
  if (chart) { try { chart.remove(); } catch { /* gone */ } chart = null; }
  realSeries = null; targetLine = null; targetPrice = null;
}
