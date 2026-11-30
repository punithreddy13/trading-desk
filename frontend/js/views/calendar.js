import { money, pnlClass, num, esc } from "../util.js";
import { api } from "../api.js";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];
const MON_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
  "Sep", "Oct", "Nov", "Dec"];
const DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

let cur = null;          // {year, month}
let basis = "net";       // net | gross
let yearCache = {};      // year -> payload

// Which number a cell shows. Net carries commission, swap and fees; gross is
// the raw trade result. On a high-frequency account the two diverge sharply,
// which is the whole reason the toggle exists rather than picking one.
const val = (o) => (basis === "gross" && o.gross !== undefined && o.gross !== null
  ? o.gross : o.pnl !== undefined ? o.pnl : o.net);

function kpi(label, value, cls = "", sub = "") {
  return `<div class="kpi">
    <div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value ${cls}">${value}</div>
    ${sub ? `<div class="kpi-sub">${sub}</div>` : ""}
  </div>`;
}

function kpiRow(s, monthLabel) {
  if (!s) return "";
  const v = basis === "gross" ? s.gross : s.net;
  const wr = s.win_rate === null || s.win_rate === undefined ? "—" : `${num(s.win_rate, 1)}%`;
  return `<div class="kpi-row">
    ${kpi(`${basis === "gross" ? "Gross" : "Net"} P&L`, money(v, { sign: true }),
          pnlClass(v), esc(monthLabel))}
    ${kpi("Win rate", wr, "",
          s.wins + s.losses ? `${s.wins}W · ${s.losses}L` : "no closed trades")}
    ${kpi("Trades", s.trades, "",
          `${s.trading_days} trading day${s.trading_days === 1 ? "" : "s"}`)}
    ${kpi("Green days", s.green_days, s.green_days ? "pos" : "mut", "closed positive")}
    ${kpi("Red days", s.red_days, s.red_days ? "neg" : "mut", "closed negative")}
  </div>`;
}

function dayCell(d, todayIso) {
  const v = val(d);
  const cls = !d.has_activity ? "" : v > 0.005 ? "profit" : v < -0.005 ? "loss" : "";
  const marks = [
    d.goal_reached ? "✅" : "",
    d.violations > 0 || d.loss_limit_hit ? "🔴" : "",
  ].join("");
  return `<div class="cal-cell ${cls} ${d.date === todayIso ? "today" : ""}"
    title="${esc(d.date)}${d.has_activity
      ? ` · net ${money(d.pnl, { sign: true })} · gross ${money(d.gross, { sign: true })}`
      : " · no trades"}">
    <div class="cal-day">${d.day}</div>
    ${marks ? `<div class="cal-marks">${marks}</div>` : ""}
    ${d.has_activity ? `
      <div class="cal-pnl ${pnlClass(v)}">${money(v, { sign: true })}</div>
      <div class="cal-meta">${d.trades} trade${d.trades === 1 ? "" : "s"} · ${num(d.lots)} lots</div>`
      : `<div class="cal-meta" style="margin-top:auto;color:var(--faint)">—</div>`}
  </div>`;
}

// A week's daily run, drawn as a cumulative line. Flat when the week has one
// trading day, which is honest -- there is no shape to show.
function sparkline(days) {
  const pts = [];
  let run = 0;
  for (const d of days) { run += d; pts.push(run); }
  if (pts.length < 2) return "";
  const lo = Math.min(0, ...pts), hi = Math.max(0, ...pts);
  const span = hi - lo || 1;
  const w = 62, h = 20;
  const path = pts.map((p, i) =>
    `${(i / (pts.length - 1) * w).toFixed(1)},${(h - (p - lo) / span * h).toFixed(1)}`).join(" ");
  const up = pts[pts.length - 1] >= 0;
  const zero = (h - (0 - lo) / span * h).toFixed(1);
  return `<svg class="spark-wk" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <line x1="0" y1="${zero}" x2="${w}" y2="${zero}" class="spk-zero"></line>
    <polyline points="${path}" class="spk-line ${up ? "up" : "down"}"></polyline>
  </svg>`;
}

function weekCard(w, cells) {
  const range = `${w.start.slice(5).replace("-", "/")} – ${w.end.slice(5).replace("-", "/")}`;
  const v = basis === "gross" && w.gross !== undefined ? w.gross : w.pnl;
  const inWeek = cells.filter((c) => c.date >= w.start && c.date <= w.end);
  return `<div class="week-card">
    <div class="wk-top">
      <div>
        <div class="wk-range">Week ${esc(range)}</div>
        <div class="wk-meta">${w.trading_days} trading day${w.trading_days === 1 ? "" : "s"}</div>
      </div>
      ${w.trading_days ? sparkline(inWeek.map(val)) : ""}
      <div class="wk-pnl ${pnlClass(v)}">${w.trading_days ? money(v, { sign: true }) : "—"}</div>
    </div>
    ${w.trading_days ? `<div class="wk-meta">
      ${w.trades} trades · ${num(w.lots)} lots ·
      best <span class="pos">${money(w.biggest_win)}</span> ·
      worst <span class="${w.biggest_loss < 0 ? "neg" : "mut"}">${money(w.biggest_loss)}</span>
    </div>` : ""}
  </div>`;
}

function yearStrip(y, activeMonth) {
  if (!y) return "";
  const shade = (v) => {
    if (v === null || v === undefined) return "";
    const t = y.max_abs ? Math.min(Math.abs(v) / y.max_abs, 1) : 0;
    // scaled across every month shown, so a strong month reads as strong
    return `background:${v >= 0
      ? `rgba(34,197,94,${(0.10 + t * 0.30).toFixed(3)})`
      : `rgba(239,68,68,${(0.10 + t * 0.30).toFixed(3)})`}`;
  };
  return `<div class="card section-gap">
    <div class="card-title">${y.year} by month
      <span class="mut" style="text-transform:none;letter-spacing:0">
        · ${basis} per month · click a month to open it</span></div>
    <div class="year-strip">
      ${y.months.map((m) => {
        const v = basis === "gross" ? m.gross : m.net;
        const has = v !== null && v !== undefined;
        return `<button class="yr-cell ${m.month === activeMonth ? "active" : ""}
          ${has ? "" : "empty"}" data-month="${m.month}" style="${shade(v)}"
          title="${MONTHS[m.month - 1]}${has
            ? ` · ${money(v, { sign: true })} · ${m.trades} trades` : " · no trades"}">
          <div class="yr-mon">${MON_SHORT[m.month - 1]}</div>
          <div class="yr-val ${has ? pnlClass(v) : "mut"}">${has ? money(v, { sign: true }) : "—"}</div>
          <div class="yr-sub">${has ? `${m.trades} trades` : ""}</div>
        </button>`;
      }).join("")}
    </div>
  </div>`;
}

export async function render(el) {
  const today = new Date();
  if (!cur) cur = { year: today.getFullYear(), month: today.getMonth() + 1 };

  let cal;
  try {
    cal = await api.calendar(cur.year, cur.month);
  } catch (e) {
    el.innerHTML = `<div class="banner danger"><div class="banner-body">${esc(e.message)}</div></div>`;
    return;
  }
  if (!yearCache[cur.year]) {
    try { yearCache[cur.year] = await api.calendarYear(cur.year); } catch { /* strip is optional */ }
  }

  // the BROKER's date -- the browser's clock is not the trading day
  const todayIso = cal.server_today || today.toISOString().slice(0, 10);
  const firstWeekday = cal.days[0].weekday; // 0=Mon
  const blanks = Array.from({ length: firstWeekday },
    () => `<div class="cal-cell empty"></div>`).join("");
  const monthLabel = `${MONTHS[cal.month - 1]} ${cal.year}`;

  el.innerHTML = `
  <div class="cal-header">
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
      <div class="cal-nav">
        <button class="btn sm" id="cal-prev">‹</button>
        <button class="btn sm" id="cal-next">›</button>
        <button class="btn sm" id="cal-today">today</button>
      </div>
      <div class="cal-month">${monthLabel}</div>
      <div class="seg" id="cal-basis">
        <button class="seg-btn ${basis === "net" ? "on" : ""}" data-basis="net">Net</button>
        <button class="seg-btn ${basis === "gross" ? "on" : ""}" data-basis="gross">Gross</button>
      </div>
    </div>
  </div>

  ${kpiRow(cal.summary, monthLabel)}

  <div class="cal-grid-wrap section-gap">
    <div>
      <div class="cal-grid" style="margin-bottom:6px">${DOW.map((d) => `<div class="cal-dow">${d}</div>`).join("")}</div>
      <div class="cal-grid">${blanks}${cal.days.map((d) => dayCell(d, todayIso)).join("")}</div>
      <div class="stat-sub" style="margin-top:10px">✅ daily goal reached &nbsp;·&nbsp; 🔴 risk rule broken / loss limit hit</div>
    </div>
    <div class="week-cards">
      <div class="card-title" style="margin:0 0 2px">Weekly summary</div>
      ${cal.weeks.map((w) => weekCard(w, cal.days)).join("")}
    </div>
  </div>

  ${yearStrip(yearCache[cur.year], cur.month)}

  <div class="note section-gap"><b>Net</b> includes commission, swap and fees;
    <b>gross</b> is the raw trade result. Win rate is counted per <b>trade</b>,
    not per day. Days with no trades stay blank rather than showing a zero — an
    untraded day is not a break-even day.</div>`;

  const nav = (dm) => {
    let m = cur.month + dm, y = cur.year;
    if (m < 1) { m = 12; y--; }
    if (m > 12) { m = 1; y++; }
    cur = { year: y, month: m };
    render(el);
  };
  el.querySelector("#cal-prev").onclick = () => nav(-1);
  el.querySelector("#cal-next").onclick = () => nav(1);
  el.querySelector("#cal-today").onclick = () => { cur = null; render(el); };
  el.querySelectorAll("[data-basis]").forEach((b) => {
    b.onclick = () => { basis = b.dataset.basis; render(el); };
  });
  el.querySelectorAll("[data-month]").forEach((b) => {
    b.onclick = () => { cur = { year: cur.year, month: Number(b.dataset.month) }; render(el); };
  });
}
