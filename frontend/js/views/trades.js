import { money, pnlClass, num, esc, fmtTime, sourceOf, toast } from "../util.js";
import { api } from "../api.js";
import { state } from "../store.js";

// Which positions the currently-rendered table is showing. While this is
// unchanged we patch cells in place instead of rewriting innerHTML — a rewrite
// resets the wrapper's scrollLeft to 0, which on a phone means the table snaps
// back to the first column every tick while you are trying to read the P&L.
let renderedSig = null;
// The risk-sized stop buttons, one per entry. Add or remove a number here and
// every row follows -- they stay one click each, no dropdown.
const RISK_STEPS = [2, 3, 4];
// Scale-out sizes. What you actually get is snapped DOWN to the broker's lot
// step, so on small positions these are requests, not guarantees -- the
// confirm dialog shows the real lots before anything closes.
const TP_STEPS = [50, 30];
const openActs = new Set();   // tickets whose menu is dropped open (survives redraws)
let stopTf = "M15";
let stopRiskPct = 2.0;   // fallback if a button somehow carries no data-pct

// Display order of the symbol lists; anything unrecognised falls into "Other".
const GROUPS = [
  { key: "XAU", label: "XAUUSD · Gold", re: /^XAU|^GOLD/i },
  { key: "NAS", label: "NAS100", re: /^NAS|^US100|^USTEC|^NDX/i },
  { key: "BTC", label: "BTCUSD", re: /^BTC/i },
  { key: "OTH", label: "Other", re: /./ },
];
const groupOf = (sym) => GROUPS.find((g) => g.re.test(sym || "")) || GROUPS[3];

// ---- per-symbol TradingView (lightweight-charts) panels ----------------------
const loadLS = (k) => { try { return JSON.parse(localStorage.getItem(k) || "{}") || {}; } catch { return {}; } };
const saveLS = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } };
const chartTf = loadLS("vd.chartTf");        // group key -> timeframe (remembered)
// group|tf -> how far the visible window sits from the LAST bar ({fromEnd, toEnd}, in bars).
// Your zoom survives the full table redraw that happens whenever a trade opens or closes,
// but only for this visit: opening Live Trades again (or reloading) re-frames the open trades.
let chartViews = {};
const persistViews = () => {};
const charts = {};           // group key -> {chart, series, lines, sym, tf}
let latestPositions = [];
let chartsOn = true;
try { chartsOn = localStorage.getItem("vd.charts") !== "off"; } catch {}
let candleTimer = null;
let clockTimer = null;
let chartHost = null;
let fitObs = null;

// The candle chart lives inside the trades table. Sized as "100% of the cell" it held the
// table at its own width, so the card scrolled sideways and clipped the price axis. Size it
// to the VISIBLE width of the table box instead (and keep it pinned while the table scrolls).
function fitCharts() {
  const wrap = chartHost?.querySelector(".grp-chart")?.closest(".table-wrap");
  if (!wrap) return;
  const td = wrap.querySelector("tr.chart-row td");
  const cs = td ? getComputedStyle(td) : null;
  const pad = cs ? parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) : 28;
  chartHost.style.setProperty("--grp-w", Math.max(200, Math.floor(wrap.clientWidth - pad)) + "px");
}

// Record each chart's CURRENT window (not just the last range event, which can be skipped
// while a candle refresh is applying) right before it is torn down or the page goes away.
function saveView(k, c) {
  try {
    const rg = c.ready && c.nBars ? c.chart.timeScale().getVisibleLogicalRange() : null;
    if (rg) chartViews[`${k}|${c.tf}`] = { fromEnd: c.nBars - 1 - rg.from, toEnd: c.nBars - 1 - rg.to };
  } catch { /* chart already removed */ }
}
function saveAllViews() {
  for (const [k, c] of Object.entries(charts)) saveView(k, c);
}

// Default view: from a little before the oldest open trade's entry candle to the newest
// candle (at least 60 candles, a few empty ones on the right), price scale fitted to it.
const RIGHT_PAD = 5, LEFT_PAD = 12, MIN_BARS = 60;
function frameTrades(c, bars, list) {
  const n = bars.length;
  const first = Math.min(...list.map((p) => p.time || Infinity));
  let i0 = bars.findIndex((b) => b.time >= first);
  if (i0 < 0) i0 = n - 1;
  const from = Math.max(0, Math.min(i0 - LEFT_PAD, n - MIN_BARS));
  c.chart.priceScale("right").applyOptions({ autoScale: true });
  c.chart.timeScale().setVisibleLogicalRange({ from, to: n - 1 + RIGHT_PAD });
}

function destroyCharts() {
  saveAllViews();
  for (const k of Object.keys(charts)) {
    try { charts[k].chart.remove(); } catch { /* already gone */ }
    delete charts[k];
  }
}

function ema(bars, n) {
  const k = 2 / (n + 1), out = [];
  let prev = null;
  for (const b of bars) {
    prev = prev === null ? b.close : b.close * k + prev * (1 - k);
    out.push({ time: b.time, value: prev });
  }
  return out.slice(n);
}

// An arrow on the candle each trade opened in, labelled with side and lots.
function entryMarkers(bars, list) {
  const ms = [];
  for (const p of list) {
    let bar = null;
    for (const b of bars) { if (b.time <= p.time) bar = b; else break; }
    if (!bar) continue;
    const buy = p.side === "BUY";
    ms.push({ time: bar.time, position: buy ? "belowBar" : "aboveBar",
      shape: buy ? "arrowUp" : "arrowDown", color: buy ? "#2bd0e0" : "#f05656",
      text: `${p.side} ${num(p.volume)}` });
  }
  return ms.sort((a, b) => a.time - b.time);
}

function drawLines(c, list) {
  for (const l of c.lines) { try { c.series.removePriceLine(l); } catch {} }
  c.lines = [];
  for (const p of list) {
    const buy = p.side === "BUY";
    const add = (price, color, title, style) => price && c.lines.push(
      c.series.createPriceLine({ price, color, lineWidth: 1, lineStyle: style,
        axisLabelVisible: true, title }));
    add(p.price_open, buy ? "#2bd0e0" : "#f05656",
        `${p.side} ${num(p.volume)} #${String(p.ticket).slice(-4)}`, 0);
    add(p.sl, "#ef4444", "SL", 2);
    add(p.tp, "#22c55e", "TP", 2);
  }
}

async function loadGroup(key, list) {
  const box = chartHost?.querySelector(`[data-chart="${key}"]`);
  if (!box || !window.LightweightCharts) return;
  const sym = list[0].symbol, tf = chartTf[key] || "M5";
  let c = charts[key];
  if (c && (c.sym !== sym || c.tf !== tf)) {
    saveView(key, c);
    try { c.chart.remove(); } catch {}
    c = null; delete charts[key];
  }
  try {
    const r = await api.candles(sym, tf, 200);
    if (!c) {
      const chart = LightweightCharts.createChart(box, {
        height: 260, autoSize: true,
        layout: { background: { color: "#04060d" }, textColor: "#9aa4b8" },
        grid: { vertLines: { color: "rgba(255,255,255,.025)" },
                horzLines: { color: "rgba(255,255,255,.025)" } },
        crosshair: { vertLine: { style: 2, color: "#cfd6e6" },
                     horzLine: { style: 2, color: "#cfd6e6" } },
        rightPriceScale: { borderColor: "rgba(255,255,255,.1)", minimumWidth: 74 },
        timeScale: { borderColor: "rgba(255,255,255,.1)", timeVisible: true },
      });
      const series = chart.addCandlestickSeries({
        upColor: "#2bd0e0", downColor: "#f05656", borderVisible: false,
        wickUpColor: "#2bd0e0", wickDownColor: "#f05656",
        priceLineColor: "#2962ff", priceLineStyle: 2 });
      const ema9 = chart.addLineSeries({ color: "#3b82f6", lineWidth: 1,
        priceLineVisible: false, lastValueVisible: false });
      const ema15 = chart.addLineSeries({ color: "#f0715a", lineWidth: 1,
        priceLineVisible: false, lastValueVisible: false });
      c = charts[key] = { chart, series, ema9, ema15, lines: [], sym, tf, nBars: 0, ready: false };
      const cc = c;
      chart.timeScale().subscribeVisibleLogicalRangeChange((rg) => {
        // remember only what the USER set (not our own restore / data loads)
        if (!rg || !cc.ready || !cc.nBars || cc.applying) return;
        chartViews[`${key}|${tf}`] = { fromEnd: cc.nBars - 1 - rg.from, toEnd: cc.nBars - 1 - rg.to };
        persistViews();
      });
    }
    if (!r.bars || !r.bars.length) return;
    c.applying = true;            // our own data load moves the range: don't record it as the user's
    c.series.setData(r.bars.map((b) => ({ time: b.time, open: b.open,
      high: b.high, low: b.low, close: b.close })));
    c.ema9.setData(ema(r.bars, 9));
    c.ema15.setData(ema(r.bars, 15));
    c.nBars = r.bars.length;
    c.series.setMarkers(entryMarkers(r.bars, list));
    c.lastClose = r.bars[r.bars.length - 1].close;
    c.hasClock = !!r.clock;
    c.closesAt = r.clock && !r.clock.stale ? r.clock.closes_at * 1000 : null;
    drawLines(c, list);
    tickClocks();
    if (!c.fitted) {
      // a rebuilt chart comes back where the user left it, not zoomed out to all 200 bars.
      // Applied again once the panel has its final width: a resize keeps the bar spacing, not
      // the range, so a range set while the box was still settling would show extra history.
      c.fitted = true;
      const v = chartViews[`${key}|${tf}`];
      const restore = () => {
        if (charts[key] !== c) return;
        if (v && Number.isFinite(v.fromEnd) && Number.isFinite(v.toEnd)) {
          c.chart.timeScale().setVisibleLogicalRange({ from: c.nBars - 1 - v.fromEnd, to: c.nBars - 1 - v.toEnd });
        } else {
          frameTrades(c, r.bars, list);
        }
      };
      restore();
      setTimeout(() => { restore(); requestAnimationFrame(() => { c.applying = false; c.ready = true; }); }, 300);
      return;
    }
    // release on the next frame, after the chart has applied the data change
    requestAnimationFrame(() => { c.applying = false; c.ready = true; });
  } catch { if (c) c.applying = false; /* leave the panel empty; next tick retries */ }
}

function tickClocks() {
  if (!chartHost) return;
  for (const [key, c] of Object.entries(charts)) {
    const n = chartHost.querySelector(`[data-clock="${key}"]`);
    if (!n) continue;
    // Sit just under the live-price tag on the axis, like TradingView.
    const y = c.lastClose == null ? null : c.series.priceToCoordinate(c.lastClose);
    if (y == null || !c.hasClock) { n.style.display = "none"; continue; }
    n.style.display = "";
    n.style.top = `${y + 11}px`;
    if (!c.closesAt) { n.textContent = "closed"; continue; }
    const sec = Math.max(0, Math.round((c.closesAt - Date.now()) / 1000));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), x = sec % 60;
    const pad = (v) => String(v).padStart(2, "0");
    n.textContent = `${h ? h + ":" : ""}${pad(m)}:${pad(x)}`;
    n.classList.toggle("soon", sec <= 10);
  }
}

function refreshCharts() {
  if (!chartHost || !chartsOn) return;
  fitCharts();
  for (const g of GROUPS) {
    const list = latestPositions.filter((p) => groupOf(p.symbol) === g);
    if (list.length && !chartFolded.has(g.key)) loadGroup(g.key, list);   // folded charts don't fetch candles
  }
}

const GROUP_ICON = { XAU: "🪙", NAS: "📈", BTC: "₿", OTH: "•" };

// symbol groups folded shut by clicking their header row (remembered)
const collapsed = new Set((() => { try { return JSON.parse(localStorage.getItem("vd.grpCollapsed") || "[]"); } catch { return []; } })());
const saveCollapsed = () => { try { localStorage.setItem("vd.grpCollapsed", JSON.stringify([...collapsed])); } catch { /* private mode */ } };
// charts folded shut with their own arrow (remembered, separate from folding the trades)
const chartFolded = new Set((() => { try { return JSON.parse(localStorage.getItem("vd.chartFolded") || "[]"); } catch { return []; } })());
const saveChartFolded = () => { try { localStorage.setItem("vd.chartFolded", JSON.stringify([...chartFolded])); } catch { /* private mode */ } };
// MT5 prices are floats: 4064.43 can arrive as 4064.4300000000003
const fmtPx = (v) => (v === null || v === undefined ? "—" : String(+Number(v).toFixed(6)));

function groupChart(g) {
  // the chart stays visible when the symbol's trades are folded away (no data-g / g-hide)
  const folded = chartFolded.has(g.key);
  return `<tr class="chart-row${folded ? " chart-folded" : ""}" data-chartrow="${g.key}"><td colspan="15">
    <div class="chart-tfs"><button class="chart-fold" data-chart-fold="${g.key}"
        title="${folded ? "Show" : "Hide"} the ${esc(g.label || g.key)} chart"><span class="grp-caret">▾</span>${folded
        ? `<span class="chart-fold-txt">${esc(g.label || g.key)} chart</span>` : ""}</button>${["M1", "M5", "M15", "H1"].map((t) =>
      `<button class="chart-tf${(chartTf[g.key] || "M5") === t ? " on" : ""}"
        data-ctf="${g.key}" data-tf="${t}">${t}</button>`).join("")}</div>
    <div class="chart-clock" data-clock="${g.key}"></div>
    <div class="grp-chart" data-chart="${g.key}"></div>
  </td></tr>`;
}

function groupHead(g, list) {
  const pl = list.reduce((s, p) => s + p.profit + p.swap, 0);
  const lots = list.reduce((s, p) => s + p.volume, 0);
  return `<tr class="grp-row g-${g.key}${collapsed.has(g.key) ? " collapsed" : ""}" data-grp="${g.key}"
    title="Click to ${collapsed.has(g.key) ? "show" : "hide"} the ${g.label.split(" ")[0]} trades"><td colspan="15">
    <span class="grp-caret">▾</span><span class="grp-icon">${GROUP_ICON[g.key]}</span>
    <span class="grp-name">${g.label}</span>
    <span class="grp-chip">${list.length} trade${list.length > 1 ? "s" : ""}</span>
    <span class="grp-chip">${num(lots)} lots</span>
    ${["BUY", "SELL"].map((sd) => {
      const ps = list.filter((p) => String(p.side).toUpperCase() === sd);
      if (!ps.length) return "";
      const spl = ps.reduce((s, p) => s + p.profit + p.swap, 0);
      return `<span class="grp-chip grp-side ${sd.toLowerCase()}" title="${ps.length} ${sd.toLowerCase()} position${ps.length > 1 ? "s" : ""}, ${num(ps.reduce((s, p) => s + p.volume, 0))} lots">
        ${ps.length} ${sd.toLowerCase()} · ${num(ps.reduce((s, p) => s + p.volume, 0))} lots ·
        <span class="num ${pnlClass(spl)}" data-f="gpl-${sd.toLowerCase()}">${money(spl, { sign: true })}</span></span>`;
    }).join("")}
    <span class="grp-pl num ${pnlClass(pl)}" data-f="gpl">${money(pl, { sign: true })}</span>
    <button class="btn sm danger-ghost" data-close-grp="${g.key}"
      style="float:right;padding:2px 10px;text-transform:none;letter-spacing:0"
      title="Close every ${g.label} position at market">Close all ${g.label.split(" ")[0]}</button>
  </td></tr>`;
}

function fmtPips(v) {
  if (v === null || v === undefined) return "—";
  return (v > 0 ? "+" : "") + v;
}

function fmtR(v) {
  if (v === null || v === undefined) return "—";
  return (v > 0 ? "+" : "") + v.toFixed(2) + "R";
}

/** Every cell whose contents change tick to tick, as {html, cls}. */
function cells(p) {
  const pl = p.profit + p.swap;
  return {
    side: { cls: `side-badge ${p.side}`,
            html: `${p.side}<span class="sb-price">${fmtPx(p.price_current)}</span>` },
    now: { cls: "mono", html: fmtPx(p.price_current) },
    pips: { cls: `mono ${pnlClass(p.pips)}`, html: fmtPips(p.pips) },
    rr: { cls: `mono ${pnlClass(p.rr)}`, html: fmtR(p.rr) },
    mfe: { cls: "mono pos",
           html: p.mfe_pips === null || p.mfe_pips === undefined ? "—" : "+" + p.mfe_pips },
    mae: { cls: `mono ${p.mae_pips ? "neg" : "mut"}`,
           html: p.mae_pips === null || p.mae_pips === undefined
             ? "—" : (p.mae_pips > 0 ? "-" : "") + p.mae_pips },
    sl: { cls: `mono ${p.sl ? "" : "neg"}`, html: p.sl ? fmtPx(p.sl) : "none ⚠" },
    tp: { cls: "mono", html: p.tp ? fmtPx(p.tp) : "—" },
    swap: { cls: `mono ${pnlClass(p.swap)}`, html: money(p.swap, { sign: true }) },
    pl: { cls: `mono ${pnlClass(pl)}`, html: `<b>${money(pl, { sign: true })}</b>` },
  };
}

function patch(el, positions, floating) {
  const tot = el.querySelector("[data-f=floating]");
  if (tot) {
    tot.className = `num ${pnlClass(floating)}`;
    tot.textContent = `floating ${money(floating, { sign: true })}`;
  }
  for (const g of GROUPS) {
    const list = positions.filter((p) => groupOf(p.symbol) === g);
    const n = el.querySelector(`tr[data-grp="${g.key}"] [data-f=gpl]`);
    if (!n) continue;
    const pl = list.reduce((s, p) => s + p.profit + p.swap, 0);
    n.className = `num ${pnlClass(pl)}`;
    n.textContent = money(pl, { sign: true });
    for (const sd of ["buy", "sell"]) {          // live P&L of the buys / sells chips
      const s = el.querySelector(`tr[data-grp="${g.key}"] [data-f="gpl-${sd}"]`);
      if (!s) continue;
      const v = list.filter((p) => String(p.side).toLowerCase() === sd).reduce((a, p) => a + p.profit + p.swap, 0);
      s.className = `num ${pnlClass(v)}`;
      s.textContent = money(v, { sign: true });
    }
  }
  for (const p of positions) {
    const row = el.querySelector(`tr[data-ticket="${p.ticket}"]`);
    if (!row) return false;               // shape drifted — force a full redraw
    for (const [field, v] of Object.entries(cells(p))) {
      const node = row.querySelector(`[data-f="${field}"]`);
      if (!node) continue;
      if (node.innerHTML !== v.html) node.innerHTML = v.html;
      if (node.className !== v.cls) node.className = v.cls;
    }
  }
  return true;
}

function rowHtml(p) {
  const src = sourceOf(p.magic);
          const c = cells(p);
          const open = openActs.has(p.ticket);
          const gk = groupOf(p.symbol).key, hide = collapsed.has(gk) ? " g-hide" : "";
          return `<tr data-ticket="${p.ticket}" data-g="${gk}" class="pos-row${open ? " open" : ""}${hide}" title="Click to manage this trade">
            <td><span class="acts-caret">▸</span><b>${esc(p.symbol)}</b></td>
            <td><span class="${c.side.cls}" data-f="side">${c.side.html}</span></td>
            <td class="mono">${num(p.volume)}</td>
            <td class="mono">${fmtPx(p.price_open)}</td>
            <td class="${c.now.cls}" data-f="now">${c.now.html}</td>
            <td class="${c.pips.cls}" data-f="pips">${c.pips.html}</td>
            <td class="${c.rr.cls}" data-f="rr">${c.rr.html}</td>
            <td class="${c.mfe.cls}" data-f="mfe">${c.mfe.html}</td>
            <td class="${c.mae.cls}" data-f="mae">${c.mae.html}</td>
            <td class="${c.sl.cls}" data-f="sl">${c.sl.html}</td>
            <td class="${c.tp.cls}" data-f="tp">${c.tp.html}</td>
            <td class="${c.swap.cls}" data-f="swap">${c.swap.html}</td>
            <td class="${c.pl.cls}" data-f="pl">${c.pl.html}</td>
            <td><span class="src-badge ${src.cls}">${esc(src.label)}</span></td>
            <td class="mut">${fmtTime(p.time)}</td>
          </tr>
          <tr class="act-row${open ? " open" : ""}${hide}" data-acts="${p.ticket}" data-g="${gk}"><td colspan="15" class="row-acts">
              <button class="btn sm ghost" data-stop="${p.ticket}" data-mode="c2c"
                title="Move the stop to your entry price — break-even, risk off">SL c2c</button>
              ${RISK_STEPS.map((pct) => `<button class="btn sm ghost"
                data-stop="${p.ticket}" data-mode="risk_pct" data-pct="${pct}"
                title="Stop sized so a full stop-out costs ${pct}% of equity">SL ${pct}%</button>`).join("")}
              <span class="act-sep"></span>
              ${TP_STEPS.map((pct) => `<button class="btn sm ok-ghost"
                data-partial="${p.ticket}" data-pct="${pct}"
                title="Close ${pct}% of this position at market, bank the profit">TP ${pct}%</button>`).join("")}
              <button class="btn sm ok-ghost" data-partial="${p.ticket}" data-runner="1"
                title="Bank everything except the broker's minimum lot — leaves a runner open">runner</button>
              <button class="btn sm danger-ghost" data-close="${p.ticket}">close</button></td>
          </tr>`;
}

function bindOnce(el) {
  if (!el.dataset.ctfBound) {
    el.dataset.ctfBound = "1";
    el.addEventListener("click", (e) => {
      // click a symbol's header row (not its Close-all button): fold / unfold its trades
      const gr = e.target.closest("tr.grp-row");
      if (gr && !e.target.closest("button")) {
        const k = gr.dataset.grp;
        const shut = !collapsed.has(k);
        if (shut) collapsed.add(k); else collapsed.delete(k);
        saveCollapsed();
        gr.classList.toggle("collapsed", shut);
        gr.title = `Click to ${shut ? "show" : "hide"} these trades`;
        el.querySelectorAll(`tr[data-g="${k}"]`).forEach((r) => r.classList.toggle("g-hide", shut));
        if (!shut && chartsOn) refreshCharts();
        return;
      }
      const t = e.target.closest("[data-chart-toggle]");
      if (t) {
        chartsOn = !chartsOn;
        try { localStorage.setItem("vd.charts", chartsOn ? "on" : "off"); } catch {}
        t.textContent = chartsOn ? "Charts: on" : "Charts: off";
        el.querySelector(".card")?.classList.toggle("charts-off", !chartsOn);
        if (chartsOn) refreshCharts();
        return;
      }
      // Close every open position at market, one confirm for the lot.
      // ...or just one symbol's positions, from the button on its group row.
      const ca = e.target.closest("[data-close-all], [data-close-grp]");
      if (ca) {
        const gk = ca.dataset.closeGrp;
        const list = latestPositions.filter((p) => !gk || groupOf(p.symbol).key === gk);
        if (!list.length) return;
        const pl = list.reduce((s, p) => s + p.profit + p.swap, 0);
        const lines = list.map((p) => `  ${p.side} ${num(p.volume)} ${p.symbol} #${p.ticket}  ${money(p.profit + p.swap, { sign: true })}`).join("\n");
        if (!confirm(`CLOSE ALL ${list.length} position${list.length > 1 ? "s" : ""} at market?\n\n${lines}\n\nTotal right now: ${money(pl, { sign: true })}`)) return;
        ca.disabled = true;
        (async () => {
          let ok = 0; const bad = [];
          for (const p of list) {
            try {
              const r = await api.closePosition(p.ticket);
              if (r.ok) ok++; else bad.push(`#${p.ticket}: ${r.message}`);
            } catch (err) { bad.push(`#${p.ticket}: ${err.message}`); }
          }
          toast(bad.length ? `Closed ${ok}/${list.length}. Failed: ${bad.join("; ")}` : `Closed all ${ok}`,
                bad.length ? "err" : "ok");
          ca.disabled = false;
        })();
        return;
      }
      // Click a trade to drop its management menu (SL / TP / close) open or shut.
      const pr = e.target.closest("tr.pos-row");
      if (pr) {
        const tk = Number(pr.dataset.ticket);
        const on = !openActs.has(tk);
        if (on) openActs.add(tk); else openActs.delete(tk);
        pr.classList.toggle("open", on);
        el.querySelector(`tr[data-acts="${tk}"]`)?.classList.toggle("open", on);
        return;
      }
      // the chart's own arrow: fold / unfold just the chart
      const cf = e.target.closest("[data-chart-fold]");
      if (cf) {
        const k = cf.dataset.chartFold;
        const shut = !chartFolded.has(k);
        if (shut) chartFolded.add(k); else chartFolded.delete(k);
        saveChartFolded();
        const row = el.querySelector(`tr[data-chartrow="${k}"]`);
        row?.classList.toggle("chart-folded", shut);
        cf.title = `${shut ? "Show" : "Hide"} the chart`;
        const txt = cf.querySelector(".chart-fold-txt");
        if (shut && !txt) cf.insertAdjacentHTML("beforeend", `<span class="chart-fold-txt">${esc(GROUPS.find((g) => g.key === k)?.label || k)} chart</span>`);
        if (!shut && txt) txt.remove();
        if (!shut && chartsOn) refreshCharts();
        return;
      }
      const b = e.target.closest("[data-ctf]");
      if (!b) return;
      chartTf[b.dataset.ctf] = b.dataset.tf;
      saveLS("vd.chartTf", chartTf);
      b.parentElement.querySelectorAll(".chart-tf").forEach((x) =>
        x.classList.toggle("on", x === b));
      refreshCharts();
    });
  }
}

export function render(el, live) {
  if (!live || !live.connected) {
    renderedSig = null;
    el.innerHTML = `<div class="empty-note">MT5 not connected</div>`;
    return;
  }
  const positions = (live.positions || []).slice().sort((a, b) =>
    GROUPS.indexOf(groupOf(a.symbol)) - GROUPS.indexOf(groupOf(b.symbol))
    || (a.time || 0) - (b.time || 0));
  const floating = positions.reduce((s, p) => s + p.profit + p.swap, 0);

  bindOnce(el);
  if (!positions.length) {
    renderedSig = null;
    destroyCharts();
    el.innerHTML = `<div class="card"><div class="empty-note">No open positions.</div></div>`;
    return;
  }

  latestPositions = positions;
  chartHost = el;
  if (!fitObs && window.ResizeObserver) {
    fitObs = new ResizeObserver(() => fitCharts());
    fitObs.observe(el);
  }
  if (!candleTimer) {
    candleTimer = setInterval(refreshCharts, 5000);
    clockTimer = setInterval(tickClocks, 1000);
  }
  const sig = positions.map((p) => p.ticket).join(",");
  if (sig === renderedSig && patch(el, positions, floating)) return;
  renderedSig = sig;
  destroyCharts();

  // A full redraw still happens when the position set changes, or after a
  // momentary MT5 dropout. Carry the sideways scroll across it so a blip
  // doesn't yank the table back to the first column mid-read.
  const prevScroll = el.querySelector(".table-wrap")?.scrollLeft || 0;

  el.innerHTML = `
  <div class="card${chartsOn ? "" : " charts-off"}">
    <div class="card-title">Open positions
      <button class="btn sm ghost" data-chart-toggle="1" style="margin-left:12px;text-transform:none;letter-spacing:0">
        ${chartsOn ? "Charts: on" : "Charts: off"}</button>
      <span class="num ${pnlClass(floating)}" data-f="floating"
            style="font-size:14px;text-transform:none;letter-spacing:0">
        floating ${money(floating, { sign: true })}</span>
    </div>
    <div class="table-wrap"><table class="pos-table">
      <thead><tr>
        <th>Symbol</th><th>Side · live</th><th>Lots</th><th>Entry</th><th>Now</th>
        <th>Pips</th><th>R</th>
        <th title="Max favorable excursion — best pips it touched">Peak ▲</th>
        <th title="Max adverse excursion — worst pips against you">Peak ▼</th>
        <th>SL</th><th>TP</th><th>Swap</th><th>P&amp;L</th>
        <th style="white-space:nowrap">Source
          <button class="btn sm danger-ghost" data-close-all="1"
            style="margin-left:8px;padding:2px 8px;text-transform:none;letter-spacing:0;vertical-align:middle"
            title="Close every open position on this account at market">Close all</button></th>
        <th>Opened</th>
      </tr></thead>
      <tbody>
        ${GROUPS.map((g) => {
          const list = positions.filter((p) => groupOf(p.symbol) === g);
          return list.length ? groupHead(g, list) + list.map(rowHtml).join("") + groupChart(g) : "";
        }).join("")}
      </tbody>
    </table></div>
  </div>`;
  refreshCharts();
  if (prevScroll) {
    const w = el.querySelector(".table-wrap");
    if (w) w.scrollLeft = prevScroll;
  }

  // One-click stop placement. Always QUOTES first and shows the numbers, so a
  // stop is never moved on a guess -- and a move that WIDENS risk needs a
  // second, explicit confirmation rather than sliding through the same yes.
  el.querySelectorAll("[data-stop]").forEach((btn) => {
    btn.onclick = async () => {
      const ticket = Number(btn.dataset.stop);
      const mode = btn.dataset.mode;
      const body = { ticket, mode, timeframe: stopTf,
                     risk_pct: Number(btn.dataset.pct) || stopRiskPct };
      btn.disabled = true;
      try {
        const q = await api.stopQuote(body);
        const cur = q.current_sl ? q.current_sl : "none";
        // A stop past entry in the profitable direction is LOCKED-IN PROFIT,
        // not risk. Calling that "risk $351" inverts what you are approving.
        const outcome = (o) => {
          if (!o || o.unbounded) return "no stop — unbounded";
          if (o.locked !== null && o.locked !== undefined)
            return `locks in ${money(o.locked)}`;
          if (o.risk === null || o.risk === undefined) return "unknown";
          return `risk ${money(o.risk)}`;
        };
        let msg = `${q.symbol} #${ticket} (${q.side} ${q.volume})

`
          + `stop     ${cur}  ->  ${q.new_sl}
`
          + `outcome  ${outcome(q.before)}  ->  ${outcome(q.after)}

${q.reason}`;
        if (q.widens) {
          msg += `

WARNING: this moves the stop AWAY from price and INCREASES`
               + ` your risk. Apply anyway?`;
        }
        if (!confirm(msg)) { btn.disabled = false; return; }
        const r = await api.setStop({ ...body, allow_widen: q.widens });
        toast(r.ok ? `#${ticket} stop -> ${r.new_sl}`
                   : `stop failed: ${r.message}`, r.ok ? "ok" : "err");
      } catch (e) {
        toast(`stop failed: ${e.message}`, "err");
      }
      btn.disabled = false;
    };
  });

  // Scale-out. Quotes first because lot granularity means the percentage you
  // ask for is rarely the percentage you get -- 50% of 0.03 lots snaps to 0.01.
  el.querySelectorAll("[data-partial]").forEach((btn) => {
    btn.onclick = async () => {
      const ticket = Number(btn.dataset.partial);
      const pct = Number(btn.dataset.pct) || 50;
      btn.disabled = true;
      try {
        const mode = btn.dataset.runner ? "runner" : "pct";
        const q = await api.partialQuote({ ticket, pct, mode });
        if (!q.feasible) {
          toast(q.reason, "err");
          btn.disabled = false;
          return;
        }
        const banked = q.realized === null || q.realized === undefined
          ? "unknown" : money(q.realized, { sign: true });
        const msg = `${q.symbol} #${ticket} (${q.side} ${q.volume})

`
          + `close     ${q.lots_to_close} lots  (${q.pct_actual}% of the position)
`
          + (mode === "runner" ? `keeping   the ${q.lots_remaining} minimum running
` : "")
          + `leaving   ${q.lots_remaining} lots open
`
          + `banks     ${banked} at the current price

`
          + `Position P&L right now: ${money(q.floating_now || 0, { sign: true })}`;
        if (!confirm(msg)) { btn.disabled = false; return; }
        const r = await api.partialClose({ ticket, pct, mode });
        toast(r.ok ? `#${ticket} closed ${r.lots_to_close} lots, ${r.lots_remaining} left`
                   : `partial failed: ${r.message}`, r.ok ? "ok" : "err");
      } catch (e) {
        toast(`partial failed: ${e.message}`, "err");
      }
      btn.disabled = false;
    };
  });

  el.querySelectorAll("[data-close]").forEach((btn) => {
    btn.onclick = async () => {
      const ticket = Number(btn.dataset.close);
      if (!confirm(`Close position #${ticket} at market?`)) return;
      btn.disabled = true;
      try {
        const r = await api.closePosition(ticket);
        toast(r.ok ? `#${ticket} closed` : `close failed: ${r.message}`, r.ok ? "ok" : "err");
      } catch (e) {
        toast(`close failed: ${e.message}`, "err");
      }
    };
  });
}

export function teardown() {
  clearInterval(candleTimer); candleTimer = null;
  clearInterval(clockTimer); clockTimer = null;
  destroyCharts(); chartHost = null;
  chartViews = {};            // next visit to Live Trades starts framed on the open trades again
  renderedSig = null;
  if (fitObs) { fitObs.disconnect(); fitObs = null; }
}
