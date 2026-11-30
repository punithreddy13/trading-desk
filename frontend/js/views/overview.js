import { $, money, pnlClass, num, pct, esc, fmtTime, fmtDur } from "../util.js";
import { api } from "../api.js";

let analyticsCache = null;
let analyticsAt = 0;
let scoreCache = null;
let scoreAt = 0;
let snapshotsCache = [];
let snapshotsAt = 0;
let tick = null;

const FOLDER = { High: "🔴", Medium: "🟠", Low: "🟡", Holiday: "⚪" };

function evClock(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit",
  });
}

function todayNewsCard(news) {
  const rows = news?.today || [];
  const nxt = news?.next;
  const blackout = news?.blackout?.active;

  if (!rows.length) {
    return `<div class="card">
      <div class="card-title">Today's high-impact USD news</div>
      <div class="empty-note" style="padding:12px 0">
        No red-folder USD releases today.${nxt
          ? ` Next: <b>${esc(nxt.title)}</b> in
              <span class="js-cd" data-ts="${nxt.ts}">${fmtDur(nxt.in_sec)}</span>.`
          : ""}
      </div>
    </div>`;
  }

  return `<div class="card ${blackout ? "news-live" : ""}">
    <div class="card-title">Today's high-impact USD news</div>
    <div class="table-wrap"><table>
      <thead><tr><th>Time</th><th>Impact</th><th>Event</th>
        <th class="r">Actual</th><th class="r">Forecast</th>
        <th class="r">Previous</th><th class="r">In</th></tr></thead>
      <tbody>${rows.map((e) => {
        const s = e.surprise;
        const scls = s === null || s === undefined ? "mut" : s > 0 ? "pos" : s < 0 ? "neg" : "mut";
        return `<tr class="${e.tier1 ? "tier1" : ""} ${e.released ? "done-row" : ""}">
          <td class="mono">${esc(evClock(e.ts))}</td>
          <td>${FOLDER[e.impact] || "⚪"} <span class="mut">${esc(e.currency)}</span></td>
          <td><b>${esc(e.title)}</b>${e.tier1 ? ` <span class="tier-tag">TIER 1</span>` : ""}</td>
          <td class="r">${e.actual !== null && e.actual !== undefined
            ? `<b>${esc(e.actual)}</b>${s !== null && s !== undefined
                ? ` <span class="${scls}">(${s > 0 ? "+" : ""}${num(s, 2)})</span>` : ""}`
            : `<span class="mut">—</span>`}</td>
          <td class="r mut">${esc(e.forecast || "—")}</td>
          <td class="r mut">${esc(e.previous || "—")}</td>
          <td class="r">${e.released
            ? `<span class="mut">released</span>`
            : `<span class="js-cd" data-ts="${e.ts}">${fmtDur(e.in_sec)}</span>`}</td>
        </tr>`;
      }).join("")}</tbody></table></div>
  </div>`;
}

function statCard(label, value, cls = "", sub = "") {
  return `<div class="stat">
    <div class="stat-label">${label}</div>
    <div class="stat-value ${cls}">${value}</div>
    ${sub ? `<div class="stat-sub">${sub}</div>` : ""}
  </div>`;
}

function goalRow(label, g) {
  const done = g.reached;
  const negative = g.current < 0;
  const fillCls = done ? "done" : negative ? "negative" : "";
  const width = negative
    ? Math.min((Math.abs(g.current) / (g.target || 1)) * 100, 100)
    : g.pct;
  return `<div class="goal-row">
    <div class="goal-head">
      <span class="g-label">${label}</span>
      <span class="num ${pnlClass(g.current)}">${money(g.current, { sign: true })}
        <span class="mut">/ ${money(g.target)}</span></span>
    </div>
    <div class="progress"><div class="progress-fill ${fillCls}" style="width:${width}%"></div></div>
    ${done ? `<div class="goal-done-msg">✓ Goal completed. Stop trading recommended.</div>` : ""}
  </div>`;
}

function drawSpark(canvas, snaps) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w) return;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (snaps.length < 2) {
    ctx.fillStyle = "#5b6373"; ctx.font = "11px Inter, sans-serif";
    ctx.fillText("collecting equity history…", 10, h / 2);
    return;
  }
  const vals = snaps.map((s) => s.equity);
  const min = Math.min(...vals), max = Math.max(...vals);
  const pad = (max - min) * 0.15 || 1;
  const y = (v) => h - 6 - ((v - (min - pad)) / (max - min + 2 * pad)) * (h - 12);
  const x = (i) => 4 + (i / (snaps.length - 1)) * (w - 8);
  const up = vals[vals.length - 1] >= vals[0];
  const color = up ? "#2dd483" : "#f6465d";

  ctx.beginPath();
  snaps.forEach((s, i) => (i ? ctx.lineTo(x(i), y(s.equity)) : ctx.moveTo(x(i), y(s.equity))));
  ctx.strokeStyle = color; ctx.lineWidth = 1.8; ctx.stroke();

  ctx.lineTo(x(snaps.length - 1), h); ctx.lineTo(x(0), h); ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, up ? "rgba(45,212,131,.18)" : "rgba(246,70,93,.18)");
  grad.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = grad; ctx.fill();
}

// ---- Score: six-axis quality read, rendered as a radar ----------------
// Geometry note: the polygon is drawn from the SAME axis order the backend
// returns, so a label can never drift onto a neighbour's vertex.
function radarSVG(axes, size = 240) {
  const cx = size / 2, cy = size / 2 + 6, r = size * 0.34;
  const n = axes.length;
  const pt = (i, frac) => {
    const ang = -Math.PI / 2 + (i * 2 * Math.PI) / n;
    return [cx + Math.cos(ang) * r * frac, cy + Math.sin(ang) * r * frac];
  };
  const ring = (frac) =>
    axes.map((_, i) => pt(i, frac).map((v) => v.toFixed(1)).join(",")).join(" ");

  const rings = [1, 0.66, 0.33].map((f) =>
    `<polygon points="${ring(f)}" class="rd-ring"></polygon>`).join("");
  const spokes = axes.map((_, i) => {
    const [x, y] = pt(i, 1);
    return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" class="rd-spoke"></line>`;
  }).join("");

  // an axis with no data sits at the centre rather than silently scoring full
  const fracs = axes.map((ax) => (ax.score === null ? 0 : ax.score / 5));
  const poly = axes.map((_, i) => pt(i, fracs[i]).map((v) => v.toFixed(1)).join(",")).join(" ");
  const dots = axes.map((ax, i) => {
    const [x, y] = pt(i, fracs[i]);
    return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2"
      class="rd-dot ${ax.score === null ? "empty" : ""}"></circle>`;
  }).join("");

  const labels = axes.map((ax, i) => {
    const [x, y] = pt(i, 1.32);
    const ang = -Math.PI / 2 + (i * 2 * Math.PI) / n;
    const cos = Math.cos(ang);
    const anchor = Math.abs(cos) < 0.3 ? "middle" : cos > 0 ? "start" : "end";
    const raw = ax.raw === null ? "no data" : `${ax.raw}${ax.unit}`;
    return `<text x="${x.toFixed(1)}" y="${(y + 4).toFixed(1)}" text-anchor="${anchor}"
      class="rd-label"><title>${esc(axDetail(ax))}</title>${esc(ax.label)}<tspan
      class="rd-raw" x="${x.toFixed(1)}" dy="13" text-anchor="${anchor}">${esc(raw)}</tspan></text>`;
  }).join("");

  // The labels sit OUTSIDE the hexagon, so the viewBox is padded horizontally
  // to contain them -- the card clips overflow, and without this pad the two
  // widest ("Daily Return", "Calmar Ratio") lose their outer characters.
  const padX = 58;
  return `<svg viewBox="${-padX} 0 ${size + padX * 2} ${size + 30}" class="radar" role="img"
    aria-label="Six-axis trading score">
    ${rings}${spokes}
    <polygon points="${poly}" class="rd-area"></polygon>
    ${dots}${labels}
  </svg>`;
}

function scoreCard(s) {
  if (!s) return `<div class="score-card"><div class="empty-note">loading score…</div></div>`;
  const val = s.overall === null ? "—" : num(s.overall, 2);
  return `<div class="score-card">
    <div class="sc-head">
      <span class="sc-mark">◈</span><span class="sc-title">Score</span>
      ${s.reliable ? "" : `<span class="sc-provisional"
        title="Day-based axes need a longer record before they mean much">provisional</span>`}
    </div>
    ${radarSVG(s.axes)}
    <div class="sc-value">${val}<span class="sc-max">/ ${num(s.max, 0)}</span></div>
    ${s.reliable ? "" : `<div class="sc-note">${s.sample.trades} trades over
      ${s.sample.days} trading days — Consistency, Calmar and Daily Return need
      ${s.sample.min_days}+ days before this number is worth trusting.</div>`}
  </div>`;
}

// money inside an axis' explanation goes through money() so a cent account's $ view converts it
function axDetail(ax) {
  if (!ax.detail_fmt || !Array.isArray(ax.detail_money)) return ax.detail;
  let i = 0;
  return ax.detail_fmt.replace(/%s/g, () => money(ax.detail_money[i++]));
}

function axisTable(s) {
  const bar = (v) => {
    const pct = v === null ? 0 : (v / s.max) * 100;
    const cls = v === null ? "empty" : v >= 3.5 ? "good" : v >= 2 ? "mid" : "bad";
    return `<div class="ax-bar"><div class="ax-fill ${cls}" style="width:${pct}%"></div></div>`;
  };
  return `<div class="card ax-card">
    <div class="card-title">How the score is built</div>
    <div class="table-wrap"><table class="ax-table">
      <thead><tr><th>Axis</th><th class="r">Actual</th><th class="r">Score</th>
        <th>Why</th></tr></thead>
      <tbody>${s.axes.map((ax) => `<tr>
        <td><b>${esc(ax.label)}</b>${ax.lower_is_better
          ? ` <span class="mut" title="a lower number scores higher">↓</span>` : ""}</td>
        <td class="r mono">${ax.raw === null ? "—" : esc(String(ax.raw)) + esc(ax.unit)}</td>
        <td class="r mono">${ax.score === null ? "—" : num(ax.score, 2)}${bar(ax.score)}</td>
        <td class="mut">${esc(axDetail(ax))}</td>
      </tr>`).join("")}</tbody>
    </table></div>
    <div class="note">Each axis is scaled 0–${num(s.max, 0)} and the six are averaged.
      <b>These bands are ours, not FundingPips'</b> — they publish the axis names
      but not the formula, so this will not reproduce their figure.</div>
  </div>`;
}

function headlineStats(a) {
  if (!a) return "";
  const pf = a.profit_factor === null ? "∞" : num(a.profit_factor, 2);
  const pfGood = a.profit_factor === null || a.profit_factor >= 1;
  return `<div class="grid headline-grid">
    <div class="stat hl"><div class="stat-label"><span class="hl-ic pos">↗</span> Average Win</div>
      <div class="stat-value pos">${money(a.avg_win)}</div></div>
    <div class="stat hl"><div class="stat-label"><span class="hl-ic">◎</span> Win Ratio</div>
      <div class="stat-value">${num(a.win_rate, 1)}%</div></div>
    <div class="stat hl"><div class="stat-label"><span class="hl-ic neg">↘</span> Average Loss</div>
      <div class="stat-value neg">${money(a.avg_loss)}</div></div>
    <div class="stat hl"><div class="stat-label"><span class="hl-ic">▥</span> Profit Factor</div>
      <div class="stat-value ${pfGood ? "" : "neg"}">${pf}</div></div>
  </div>`;
}

function analyticsCards(a) {
  if (!a) return `<div class="empty-note">loading analytics…</div>`;
  const pf = a.profit_factor === null ? "∞" : num(a.profit_factor);
  const streak = a.current_streak === 0 ? "—"
    : a.current_streak > 0 ? `${a.current_streak} wins` : `${-a.current_streak} losses`;
  return `<div class="grid stats-grid">
    ${statCard("Trading days", a.trading_days)}
    ${statCard("Total trades", a.total_trades)}
    ${statCard("Total lots", num(a.total_lots))}
    ${statCard("Win rate", `${num(a.win_rate, 1)}%`)}
    ${statCard("Biggest win", money(a.biggest_win), "pos")}
    ${statCard("Biggest loss", money(a.biggest_loss), a.biggest_loss < 0 ? "neg" : "mut")}
    ${statCard("Avg win", money(a.avg_win), "pos")}
    ${statCard("Avg loss", money(a.avg_loss), a.avg_loss < 0 ? "neg" : "mut")}
    ${statCard("Profit factor", pf, a.profit_factor === null || a.profit_factor >= 1 ? "pos" : "neg")}
    ${statCard("Current streak", streak, a.current_streak > 0 ? "pos" : a.current_streak < 0 ? "neg" : "mut")}
    ${statCard("Best day", a.best_day ? money(a.best_day.pnl) : "—", "pos",
               a.best_day ? esc(a.best_day.date) : "")}
    ${statCard("Worst day", a.worst_day ? money(a.worst_day.pnl) : "—",
               a.worst_day && a.worst_day.pnl < 0 ? "neg" : "mut",
               a.worst_day ? esc(a.worst_day.date) : "")}
  </div>`;
}

export async function render(el, live) {
  if (!live || !live.connected) {
    el.innerHTML = `<div class="banner danger">MT5 not connected — ${esc(live?.error || "waiting for terminal")}.
      Use the ▶ Open terminal button above, or open the MT5 terminal and log in.</div>`;
    return;
  }
  const a = live.account, dep = live.deposit, pnl = live.pnl, day = live.day;

  const now = Date.now() / 1000;
  if (now - analyticsAt > 30) {
    analyticsAt = now;
    api.analytics().then((r) => { analyticsCache = r; }).catch(() => {});
  }
  if (now - scoreAt > 120) {
    scoreAt = now;
    api.score().then((r) => { scoreCache = r; }).catch(() => {});
  }
  if (now - snapshotsAt > 30) {
    snapshotsAt = now;
    api.snapshots().then((r) => { snapshotsCache = r.snapshots; }).catch(() => {});
  }


  el.innerHTML = `
  <div class="score-row">
    ${scoreCard(scoreCache)}
    <div class="score-side">
      ${headlineStats(analyticsCache)}
      ${scoreCache ? axisTable(scoreCache) : ""}
    </div>
  </div>

  <div class="grid stats-grid section-gap">
    ${statCard("Balance", money(a.balance))}
    ${statCard("Equity", money(a.equity))}
    ${statCard("Floating P&L", money(a.floating_pnl, { sign: true }), pnlClass(a.floating_pnl))}
    ${statCard("Free margin", money(a.free_margin))}
    ${statCard("Margin used", money(a.margin),
               "", a.margin_level ? `level ${num(a.margin_level, 0)}%` : "")}
    ${statCard("Open trades", day.open_trades, "", `${num(day.open_lots)} lots`)}
    ${statCard("Daily P&L", money(pnl.daily_total, { sign: true }), pnlClass(pnl.daily_total),
               `realized ${money(pnl.realized_today, { sign: true })}`)}
    ${statCard("Today's Loss", money(day.loss_today),
               day.loss_today < -0.005 ? "neg" : "mut",
               day.max_daily_loss > 0 ? `limit ${money(-day.max_daily_loss)}` : "losing trades today")}
    ${statCard("Weekly P&L", money(pnl.weekly, { sign: true }), pnlClass(pnl.weekly))}
    ${statCard("Monthly P&L", money(pnl.monthly, { sign: true }), pnlClass(pnl.monthly))}
    ${statCard("Trades today", day.trades_today, "", `${num(day.lots_today)} lots`)}
  </div>

  <div class="section-gap">${todayNewsCard(live.news)}</div>

  <div class="three-col section-gap">
    <div class="card">
      <div class="card-title">Equity — last 24h</div>
      <canvas class="spark" id="spark"></canvas>
    </div>
    <div class="card">
      <div class="card-title">Since ${dep.source === "manual" ? "starting balance" : "latest deposit"}</div>
      <div class="big-num ${pnlClass(dep.profit_since)}">${money(dep.profit_since, { sign: true })}</div>
      <div class="stat-sub" style="font-size:13px;margin-top:6px">
        <span class="${pnlClass(dep.profit_since)}">${pct(dep.growth_pct)}</span> growth
        from ${money(dep.baseline)}
      </div>
      ${dep.latest_deposit_amount ? `<div class="stat-sub" style="margin-top:8px">
        latest deposit ${money(dep.latest_deposit_amount)} · ${fmtTime(dep.latest_deposit_time)}</div>` : ""}
      ${dep.source === "manual" ? `<div class="stat-sub" style="margin-top:8px">manual baseline — change in Goals</div>` : ""}
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Goals</div>
    <div class="two-col">
      <div>${goalRow("Today", live.goals.daily)}
        ${goalRow("This week", live.goals.weekly)}</div>
      <div>${goalRow("This month", live.goals.monthly)}</div>
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Performance analytics — last 400 days</div>
    ${analyticsCards(analyticsCache)}
  </div>`;

  drawSpark($("#spark", el), snapshotsCache);
}

export function teardown() {
  if (tick) clearInterval(tick);
  tick = null;
}
