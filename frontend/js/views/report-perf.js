// Daily report → "Performance": six small panels over the last 1 / 3 / 6 months or all history.
//
//   P&L by day     one bar per trading day (green made money, red lost), worst / best day
//   Long vs short  net P&L, win rate and trade count per direction
//   Symbols        the 8 symbols with the biggest net P&L
//   Month by month newest first
//   Streaks        current run, longest winning / losing run, costliest losing run (a break-even trade ends a run)
//   Hold time      how long winners vs losers are held, and a warning when losers are held longer
//
// Days are the broker's trading days, the same days as the rest of the report. Trades the broker
// archived (net only) are not here; "Which setups make money" → All shows that total.
import { money, esc } from "../util.js";
import { loadAll } from "./report-breakdown.js";

const PERIODS = { "1M": 30, "3M": 91, "6M": 182, All: 0 };
const PERIOD_NAME = { "1M": "last month", "3M": "last 3 months", "6M": "last 6 months", All: "all history" };
let period = (() => { try { const v = localStorage.getItem("vd.pfPeriod"); return v in PERIODS ? v : "3M"; } catch { return "3M"; } })();
const isoAgo = (n) => { const d = new Date(Date.now() - n * 86400e3); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const dayLbl = (iso, o = { month: "short", day: "numeric" }) => new Date(iso + "T00:00:00").toLocaleDateString([], o);
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
function holdTxt(sec) {
  const s = Math.round(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

function head(title, sub, right = "") {
  return `<div class="pf-ttl"><div><b>${title}</b>${sub ? `<span class="pf-sub">${sub}</span>` : ""}</div>${right ? `<span class="pf-sub">${right}</span>` : ""}</div>`;
}

// label · value · detail, with a bar sized to |value| (green made money, red lost)
function barRows(rows, scaleTo) {
  const max = scaleTo ?? Math.max(1e-9, ...rows.map((r) => Math.abs(r.value)));
  return rows.map((r) => `<div class="pf-row" title="${esc(r.title || "")}">
      <div class="pf-row-top"><span class="pf-lbl">${esc(r.label)}</span>
        <span class="pf-val"><b>${r.text ?? money(r.value, { sign: true })}</b><span class="pf-sub">${r.sub}</span></span></div>
      <div class="pf-bar"><i class="${r.cls || (r.value >= 0 ? "pos" : "neg")}" style="width:${Math.max(1.2, Math.abs(r.value) / max * 100).toFixed(1)}%"></i></div>
    </div>`).join("");
}

function tally(closes, key) {
  const m = new Map();
  for (const c of closes) {
    const k = key(c);
    const r = m.get(k) || { key: k, n: 0, wins: 0, pnl: 0 };
    r.n += 1; r.pnl += c.pnl; if (c.pnl > 0) r.wins += 1;
    m.set(k, r);
  }
  return [...m.values()];
}
const wrSub = (r) => `${Math.round((r.wins / r.n) * 100)}% · ${plural(r.n, "trade")}`;

export function perfHtml() {
  return `<div class="pf-wrap">
    <div class="pf-head"><div class="pf-title">Performance <span class="pf-sub" id="pf-scope"></span></div>
      <span class="eq-range" role="group" aria-label="Period">${Object.keys(PERIODS).map((k) =>
        `<button type="button" data-pf-period="${k}" class="${k === period ? "on" : ""}">${k}</button>`).join("")}</span></div>
    <div class="pf-grid">
      ${["day", "side", "sym", "month", "streak", "hold"].map((id) =>
        `<div class="card pf-card" id="pf-${id}"><div class="empty-note">Loading…</div></div>`).join("")}
    </div></div>`;
}

// ---- P&L by day (SVG, sized to the card) -----------------------------------------------
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}
function drawDays(box, days) {
  const W = Math.max(260, Math.floor(box.clientWidth)), H = 168, L = 46, R = 4, T = 8, B = 22;
  const vals = days.map((d) => d.pnl);
  const hi = Math.max(0, ...vals), lo = Math.min(0, ...vals);
  const step = niceStep(Math.max(hi - lo, 1) / 4);
  const top = Math.max(step, Math.ceil(hi / step) * step), bot = Math.min(lo < 0 ? -step : 0, Math.floor(lo / step) * step);
  const y = (v) => T + ((top - v) / (top - bot)) * (H - T - B);
  const slot = (W - L - R) / days.length;
  const gap = slot >= 6 ? 2 : slot >= 3 ? 1 : 0;
  const bw = Math.max(1, slot - gap);
  let g = "";
  for (let v = bot; v <= top + 1e-9; v += step) {
    const yy = y(v).toFixed(1);
    g += `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" class="${Math.abs(v) < 1e-9 ? "pf-zero" : "pf-grid-l"}"/>`
      + `<text x="${L - 6}" y="${(+yy + 3.5).toFixed(1)}" class="pf-ax" text-anchor="end">${v < 0 ? "−" : ""}$${Math.abs(v) >= 1000 ? (Math.abs(v) / 1000).toFixed(Math.abs(v) % 1000 ? 1 : 0) + "k" : Math.abs(v).toFixed(step < 1 ? 2 : 0)}</text>`;
  }
  const every = Math.max(1, Math.ceil(days.length / Math.max(2, Math.floor((W - L) / 64))));
  let bars = "", labels = "", hits = "";
  days.forEach((d, i) => {
    const x = L + i * slot + gap / 2;
    const y0 = y(Math.max(0, d.pnl)), y1 = y(Math.min(0, d.pnl));
    const h = Math.max(d.pnl ? 1.5 : 0.75, y1 - y0);
    const rx = Math.min(2, bw / 2);
    bars += `<rect x="${x.toFixed(1)}" y="${(d.pnl >= 0 ? y1 - h : y0).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="${rx}" class="${d.pnl > 0 ? "pf-up" : d.pnl < 0 ? "pf-dn" : "pf-flat"}" data-i="${i}"/>`;
    hits += `<rect x="${(L + i * slot).toFixed(1)}" y="${T}" width="${slot.toFixed(1)}" height="${H - T - B}" class="pf-hit" data-i="${i}"/>`;
    if (i % every === 0) labels += `<text x="${(x + bw / 2).toFixed(1)}" y="${H - 6}" class="pf-ax" text-anchor="middle">${dayLbl(d.date)}</text>`;
  });
  box.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Net P&L per trading day">${g}${bars}${labels}${hits}</svg>`;
  const read = box.parentElement.querySelector(".pf-read");
  const rects = box.querySelectorAll("rect[data-i]:not(.pf-hit)");
  const show = (i) => {
    rects.forEach((r) => r.classList.toggle("dim", i != null && +r.dataset.i !== i));
    if (!read) return;
    if (i == null) { read.innerHTML = read.dataset.idle; return; }
    const d = days[i];
    read.innerHTML = `<b>${dayLbl(d.date, { weekday: "short", month: "short", day: "numeric" })}</b> `
      + `<b class="${d.pnl > 0 ? "pos" : d.pnl < 0 ? "neg" : ""}">${money(d.pnl, { sign: true })}</b> · ${plural(d.closes.length, "trade")}`;
  };
  box.querySelectorAll(".pf-hit").forEach((r) => {
    r.addEventListener("pointerenter", () => show(+r.dataset.i));
    r.addEventListener("click", () => show(+r.dataset.i));
  });
  box.querySelector("svg").addEventListener("pointerleave", () => show(null));
}

// ---- fill ------------------------------------------------------------------------------
let ro = null;
export async function fillPerf(el, ctx) {
  const wrap = el.querySelector(".pf-wrap");
  if (!wrap) return;
  wrap.querySelectorAll("[data-pf-period]").forEach((b) => {
    b.classList.toggle("on", b.dataset.pfPeriod === period);
    b.onclick = () => {
      period = b.dataset.pfPeriod;
      try { localStorage.setItem("vd.pfPeriod", period); } catch { /* private mode */ }
      fillPerf(el, ctx);
    };
  });
  let hist, short = "";
  try { hist = await loadAll(); } catch { hist = []; short = " · full history unavailable, showing the last 30 trading days"; }
  if (!wrap.isConnected) return;
  // the cached history plus the page's own (fresher) days, newest data wins
  const byDate = new Map(hist.map((d) => [d.date, d]));
  for (const d of ctx.days) byDate.set(d.date, d);
  const cut = PERIODS[period] ? isoAgo(PERIODS[period]) : "";
  const days = [...byDate.values()].filter((d) => !cut || d.date >= cut).sort((a, b) => a.date.localeCompare(b.date));
  const closes = days.flatMap((d) => d.closes).filter((c) => typeof c.pnl === "number")
    .sort((a, b) => (a.time || 0) - (b.time || 0));
  wrap.querySelector("#pf-scope").textContent =
    `${PERIOD_NAME[period]} · ${plural(days.length, "trading day")} · ${plural(closes.length, "trade")}${short}`;
  const $c = (id) => wrap.querySelector("#pf-" + id);
  if (!closes.length) {
    ["day", "side", "sym", "month", "streak", "hold"].forEach((id) => {
      $c(id).innerHTML = `<div class="empty-note">No closed trades in the ${esc(PERIOD_NAME[period])}.</div>`; });
    return;
  }

  // P&L by day
  const green = days.filter((d) => d.pnl > 0).length, red = days.filter((d) => d.pnl < 0).length;
  const worst = days.reduce((a, d) => (d.pnl < a.pnl ? d : a), days[0]);
  const best = days.reduce((a, d) => (d.pnl > a.pnl ? d : a), days[0]);
  const idle = `best ${money(best.pnl, { sign: true })} ${dayLbl(best.date)} · worst ${money(worst.pnl, { sign: true })} ${dayLbl(worst.date)}`;
  $c("day").innerHTML = head("P&amp;L by day", "daily net", `${green} green / ${red} red`)
    + `<div class="pf-read pf-sub" data-idle="${esc(idle)}">${idle}</div><div class="pf-chart"></div>`;
  const box = $c("day").querySelector(".pf-chart");
  drawDays(box, days);
  ro?.disconnect();
  let lastW = box.clientWidth;
  ro = new ResizeObserver(() => {
    if (!box.isConnected) { ro.disconnect(); return; }
    if (Math.abs(box.clientWidth - lastW) > 8) { lastW = box.clientWidth; drawDays(box, days); }
  });
  ro.observe(box);

  // Long vs short
  const sides = tally(closes, (c) => (c.side === "buy" ? "Long" : c.side === "sell" ? "Short" : "Other"))
    .sort((a, b) => ({ Long: 0, Short: 1 }[a.key] ?? 2) - ({ Long: 0, Short: 1 }[b.key] ?? 2));
  $c("side").innerHTML = head("Long vs short", "net P&amp;L · win rate")
    + barRows(sides.map((r) => ({ label: r.key, value: r.pnl, sub: wrSub(r) })));

  // Symbols (8 biggest by net P&L, best first)
  const syms = tally(closes, (c) => c.symbol || "?");
  const top = syms.slice().sort((a, b) => Math.abs(b.pnl) - Math.abs(a.pnl)).slice(0, 8).sort((a, b) => b.pnl - a.pnl);
  $c("sym").innerHTML = head("Symbols", syms.length > 8 ? "top 8 by net P&amp;L" : "net P&amp;L",
    syms.length > 8 ? `+${syms.length - 8} more` : "")
    + barRows(top.map((r) => ({ label: r.key, value: r.pnl, sub: wrSub(r) })));

  // Month by month (newest first)
  const months = new Map();
  for (const d of days) {
    const k = d.date.slice(0, 7);
    const m = months.get(k) || { key: k, pnl: 0, n: 0, wins: 0 };
    m.pnl += d.pnl; m.n += d.closes.length; m.wins += d.closes.filter((c) => c.pnl > 0).length;
    months.set(k, m);
  }
  const mrows = [...months.values()].sort((a, b) => b.key.localeCompare(a.key));
  $c("month").innerHTML = head("Month by month", "net P&amp;L · newest first")
    + barRows(mrows.map((m) => ({
      label: new Date(m.key + "-01T00:00:00").toLocaleDateString([], { month: "short", year: "numeric" }),
      value: m.pnl, sub: m.n ? wrSub(m) : "no trades" })));

  // Streaks (a break-even trade ends a run)
  let cur = { s: 0, n: 0, sum: 0 }, bw = null, bl = null, costly = null;
  for (const c of closes) {
    const s = c.pnl > 0 ? 1 : c.pnl < 0 ? -1 : 0;
    if (!s) { cur = { s: 0, n: 0, sum: 0 }; continue; }
    cur = s === cur.s ? { s, n: cur.n + 1, sum: cur.sum + c.pnl } : { s, n: 1, sum: c.pnl };
    if (s > 0 && (!bw || cur.n > bw.n || (cur.n === bw.n && cur.sum > bw.sum))) bw = { ...cur };
    if (s < 0 && (!bl || cur.n > bl.n || (cur.n === bl.n && cur.sum < bl.sum))) bl = { ...cur };
    if (s < 0 && (!costly || cur.sum < costly.sum)) costly = { ...cur };
  }
  const line = (k, v) => `<div class="pf-kv"><span>${k}</span><b>${v}</b></div>`;
  $c("streak").innerHTML = head("Streaks", "wins and losses in a row, net")
    + line("Current run", cur.s > 0 ? `<span class="pos">${plural(cur.n, "win")}</span> · ${money(cur.sum, { sign: true })}`
      : cur.s < 0 ? `<span class="neg">${plural(cur.n, "loss").replace("losss", "losses")}</span> · ${money(cur.sum, { sign: true })}`
        : `<span class="mut">none (last trade broke even)</span>`)
    + line("Longest winning run", bw ? `${plural(bw.n, "win")} · ${money(bw.sum, { sign: true })}` : "—")
    + line("Longest losing run", bl ? `${bl.n} loss${bl.n === 1 ? "" : "es"} · ${money(bl.sum, { sign: true })}` : "—")
    + line("Costliest losing run", costly ? `${money(costly.sum, { sign: true })} · ${costly.n} loss${costly.n === 1 ? "" : "es"}` : "—")
    + `<div class="pf-note">Expect a losing run like this again before judging the setup. A break-even trade ends a run.</div>`;

  // Hold time: winners vs losers
  const timed = closes.filter((c) => c.entry_time && c.time && c.time >= c.entry_time && c.pnl !== 0);
  const W = timed.filter((c) => c.pnl > 0), Ls = timed.filter((c) => c.pnl < 0);
  const avg = (a) => (a.length ? a.reduce((s, c) => s + (c.time - c.entry_time), 0) / a.length : null);
  const aw = avg(W), al = avg(Ls);
  let verdict = "";
  if (aw != null && al != null && aw > 0 && al > 0) {
    const r = al / aw;
    verdict = r >= 1.2 ? `<div class="pf-note warn">Losers are held ${r.toFixed(1)}× longer than winners — cutting winners early or letting losers run.</div>`
      : r <= 1 / 1.2 ? `<div class="pf-note good">Winners are held ${(1 / r).toFixed(1)}× longer than losers — you let winners run and cut losers.</div>`
        : `<div class="pf-note">Winners and losers are held about as long.</div>`;
  }
  const holdMax = Math.max(aw || 0, al || 0) || 1;
  $c("hold").innerHTML = head("Hold time", "open to close, winners vs losers")
    + (timed.length ? barRows([
      { label: "Winners", value: aw || 0, text: aw == null ? "—" : holdTxt(aw), sub: `avg · ${plural(W.length, "trade")}`, cls: "pos" },
      { label: "Losers", value: al || 0, text: al == null ? "—" : holdTxt(al), sub: `avg · ${plural(Ls.length, "trade")}`, cls: "neg" },
    ], holdMax) + verdict + `<div class="pf-note">Break-even trades and trades missing a time are left out.</div>`
      : `<div class="empty-note">No trades with open and close times.</div>`);
}
