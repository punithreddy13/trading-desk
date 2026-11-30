// "Should I be trading this right now?" — trend/chop/volume/cost, per symbol.
import { $, $$, num, esc, fmtDur, toast } from "../util.js";
import { api } from "../api.js";

// one-tap symbols under the search box: [label, symbol]
const QUICK = [["XAUUSD", "XAUUSD"], ["NAS100.r", "NAS100.r"], ["EURUSD", "EURUSD"], ["SP500.r", "SP500.r"]];

let current = "XAUUSD";
let data = null;
let watch = null;
let timer = null;
let built = false;

// Descriptive regimes, not advice. The go/caution/avoid recommendation was
// removed after a 299k-evaluation backtest found it had no predictive value
// once forward moves were normalised by ATR. See BACKTEST_FINDINGS.md.
const VERDICT = {
  trending: { label: "TRENDING", cls: "v-go" },
  mixed: { label: "MIXED", cls: "v-caution" },
  ranging: { label: "RANGING", cls: "v-avoid" },
};

const MARK = { good: "✓", warn: "!", bad: "✕" };

function verdictBadge(v, extra = "") {
  const d = VERDICT[v] || VERDICT.mixed;
  return `<span class="verdict-pill ${d.cls}">${d.label}${extra}</span>`;
}

function tfCard(t) {
  const d = VERDICT[t.regime || t.verdict] || VERDICT.mixed;
  return `<div class="tf-card ${d.cls}">
    <div class="tf-name">${esc(t.timeframe)}</div>
    <div class="tf-verdict">${d.label}</div>
    <div class="tf-score">${t.score}<span>/100</span></div>
    <div class="tf-meta">ADX ${num(t.metrics.adx, 0)} · chop ${num(t.metrics.choppiness, 0)}</div>
    <div class="tf-bias none">${esc(t.metrics.adx >= 25 ? "trend" : "no trend")}</div>
  </div>`;
}

function signalList(t) {
  return `<div class="sig-list">${t.signals.map((s) => `
    <div class="sig ${s.state}">
      <span class="sig-mark">${MARK[s.state]}</span>
      <span class="sig-label">${esc(s.label)}</span>
      <span class="sig-detail">${esc(s.detail)}</span>
    </div>`).join("")}</div>`;
}

function metricsTable(m) {
  const v = m.volume;
  const rows = [
    ["ADX (trend strength)", num(m.adx, 1), m.adx >= 25 ? "pos" : m.adx < 20 ? "neg" : ""],
    ["+DI / −DI", `${num(m.plus_di, 1)} / ${num(m.minus_di, 1)}`, ""],
    ["Choppiness", num(m.choppiness, 1),
      m.choppiness > 61.8 ? "neg" : m.choppiness < 38.2 ? "pos" : ""],
    ["Efficiency ratio", num(m.efficiency, 2),
      m.efficiency >= 0.35 ? "pos" : m.efficiency < 0.2 ? "neg" : ""],
    ["ATR (typical candle)", num(m.atr, 5), ""],
    ["ATR vs its long average", m.atr_ratio ? `${num(m.atr_ratio, 2)}x` : "—", ""],
    ["ATR as % of price", m.atr_pct_price ? `${num(m.atr_pct_price, 3)}%` : "—", ""],
    ["Spread", num(m.spread, 5), ""],
    ["Spread as % of ATR", m.spread_pct_atr ? `${num(m.spread_pct_atr, 1)}%` : "—",
      m.spread_pct_atr > 15 ? "neg" : ""],
  ];
  if (v) {
    rows.push(["Volume vs recent average", `${num(v.ratio, 2)}x`,
      v.ratio < 0.6 ? "neg" : v.ratio > 1.5 ? "pos" : ""]);
    rows.push(["Ticks per bar (now / baseline)",
      `${num(v.recent_avg, 0)} / ${num(v.baseline_avg, 0)}`, "mut"]);
    if (v.has_real_volume) {
      rows.push(["Real volume (last bar)", num(v.real_last_bar, 0), ""]);
    }
  }
  return `<div class="res-rows">${rows.map(([k, val, cls]) =>
    `<div class="res-row"><span class="res-k">${k}</span>
     <span class="res-v ${cls}">${val}</span></div>`).join("")}</div>`;
}

function watchTable(w) {
  if (!w?.symbols?.length) return `<div class="empty-note">nothing to scan</div>`;
  return `<div class="table-wrap"><table>
    <thead><tr><th>Symbol</th><th>Verdict</th><th class="r">Score</th>
      <th class="r">ADX</th><th class="r">Chop</th><th class="r">Eff</th>
      <th class="r">Vol</th></tr></thead>
    <tbody>${w.symbols.map((s) => s.error
      ? `<tr><td><b>${esc(s.symbol)}</b></td><td colspan="6" class="mut">${esc(s.error)}</td></tr>`
      : `<tr class="watch-row" data-sym="${esc(s.symbol)}">
        <td><b>${esc(s.symbol)}</b></td>
        <td>${verdictBadge(s.regime || s.verdict)}</td>
        <td class="r mono">${s.score}</td>
        <td class="r mono ${s.adx >= 25 ? "pos" : s.adx < 20 ? "neg" : ""}">${num(s.adx, 0)}</td>
        <td class="r mono ${s.choppiness > 61.8 ? "neg" : ""}">${num(s.choppiness, 0)}</td>
        <td class="r mono ${s.efficiency < 0.2 ? "neg" : ""}">${num(s.efficiency, 2)}</td>
        <td class="r mono ${s.volume_ratio < 0.6 ? "neg" : ""}">${num(s.volume_ratio, 2)}x</td>
      </tr>`).join("")}</tbody></table></div>`;
}

function paintResult(el) {
  const host = $("#mk-result", el);
  if (!host) return;
  if (!data) {
    host.innerHTML = `<div class="empty-note">Pick a symbol and check.</div>`;
    return;
  }
  const primary = data.timeframes.find((t) => t.timeframe === "M15")
    || data.timeframes[0];
  const d = VERDICT[data.overall] || VERDICT.mixed;

  host.innerHTML = `
  <div class="verdict-hero ${d.cls}">
    <div class="vh-left">
      <div class="vh-verdict">${d.label}</div>
      <div class="vh-sym">${esc(data.symbol)}</div>
    </div>
    <div class="vh-text">
      <div class="vh-headline">${esc(data.headline || primary.headline)}</div>
      <div class="vh-sub">
        Session: ${esc(primary.session.label)}.
        This is a <b>description of current conditions</b>, not a
        recommendation — it was backtested and has no predictive value.
      </div>
    </div>
  </div>

  <div class="tf-strip">${data.timeframes.map(tfCard).join("")}</div>

  <div class="two-col section-gap">
    <div class="card">
      <div class="card-title">Why — ${esc(primary.timeframe)}</div>
      ${signalList(primary)}
    </div>
    <div class="card">
      <div class="card-title">Numbers — ${esc(primary.timeframe)}</div>
      ${metricsTable(primary.metrics)}
    </div>
  </div>`;
}

function paintWatch(el) {
  const host = $("#mk-watch", el);
  if (host) host.innerHTML = watch ? watchTable(watch)
    : `<div class="empty-note">scanning…</div>`;
}

async function check(el, symbol) {
  current = (symbol || $("#mk-sym", el).value || "XAUUSD").trim();
  $("#mk-sym", el).value = current;
  $$("#mk-quick .mk-chip", el).forEach((b) => b.classList.toggle("on", b.dataset.sym.toUpperCase() === current.toUpperCase()));
  $("#mk-result", el).innerHTML = `<div class="empty-note">reading the tape…</div>`;
  try {
    data = await api.market(current);
  } catch (e) {
    data = null;
    $("#mk-result", el).innerHTML =
      `<div class="banner danger"><div class="banner-body">${esc(e.message)}</div></div>`;
    return;
  }
  paintResult(el);
}

async function refreshWatch(el) {
  try {
    watch = await api.marketWatch();
  } catch { watch = null; }
  paintWatch(el);
}

export async function render(el, live) {
  if (built && $("#mk-go", el)) return;

  // default to whatever is already open, else gold
  const open = live?.positions?.[0]?.symbol;
  if (open) current = open;

  el.innerHTML = `
  <div class="card">
    <div class="mk-bar">
      <input id="mk-sym" list="calc-pairs" value="${esc(current)}"
             placeholder="XAUUSD" autocomplete="off" spellcheck="false">
      <button class="btn primary" id="mk-go">Check conditions</button>
      <label class="chk" style="margin:0"><input type="checkbox" id="mk-auto" checked>
        <span>auto-refresh</span></label>
    </div>
    <div class="mk-quick" id="mk-quick">
      ${QUICK.map(([lbl, sym]) => `<button class="mk-chip" type="button" data-sym="${esc(sym)}">${esc(lbl)}</button>`).join("")}
    </div>
    <datalist id="calc-pairs"></datalist>
  </div>

  <div id="mk-result" class="section-gap">
    <div class="empty-note">Pick a symbol and check.</div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Scan — your open symbols</div>
    <div id="mk-watch"><div class="empty-note">scanning…</div></div>
  </div>

  <div class="note section-gap"><b>Backtested 2026-08-18 — no predictive edge.</b>
    299,085 evaluations across XAUUSD/EURUSD/GBPUSD/USDJPY/BTCUSD, Feb 2024 to
    Aug 2026. The long/short bias was directionally <b>wrong</b> on every symbol
    (47.7–48.8%, z −4.8 to −8.9) and has been removed. The old GO/AVOID verdict
    showed no edge once forward moves were normalised by ATR (median GO/AVOID
    0.77–0.97x, every symbol below 1.0) — the raw "GO precedes bigger moves"
    result was just GO periods having higher ATR. So this panel now only
    <b>describes</b> the regime. Details in <code>BACKTEST_FINDINGS.md</code>.
    <br><br>Volume here is MT5 <b>tick count</b> (how many price updates arrived),
    not contracts — a good read on activity, a loose one on true liquidity.</div>`;

  api.calcPairs().then((r) => {
    const dl = $("#calc-pairs", el);
    if (dl) dl.innerHTML = r.symbols.map((p) => `<option value="${esc(p)}">`).join("");
  }).catch(() => {});

  $("#mk-go", el).onclick = () => check(el);
  $$("#mk-quick .mk-chip", el).forEach((b) => { b.onclick = () => check(el, b.dataset.sym); });
  $("#mk-sym", el).onkeydown = (e) => { if (e.key === "Enter") check(el); };

  built = true;
  await check(el);
  refreshWatch(el);

  clearInterval(timer);
  timer = setInterval(() => {
    if (!$("#mk-auto", el)?.checked) return;
    check(el);
    refreshWatch(el);
  }, 30000);
}

export function teardown() {
  clearInterval(timer);
  timer = null;
  built = false;
}

// let the scan table drive the detail panel
document.addEventListener("click", (e) => {
  const row = e.target.closest?.(".watch-row");
  if (!row) return;
  const el = document.querySelector("#view-market");
  if (el && !el.classList.contains("hidden")) check(el, row.dataset.sym);
});
