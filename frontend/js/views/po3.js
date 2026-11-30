// PO3 signal bot — shadow recorder for the daily-open Power of Three model.
//
// The form is built once and only the live panels are patched on each poll, so a
// half-typed number is never wiped by an update (same approach as manage.js).
import { $, $$, money, num, esc, toast, pnlClass, fmtTime } from "../util.js";
import { api } from "../api.js";

let built = false;
let timer = null;

const STATE_LABEL = {
  disabled: ["Bot is off", "mut"],
  no_data: ["No M1 data from MT5", "warn"],
  no_day_open: ["Cannot find the 00:00 UTC bar", "warn"],
  waiting_window: ["Waiting for the 01:00 UTC window", "mut"],
  no_sweep: ["Watching — price has not crossed the daily open", "mut"],
  swept_awaiting_reclaim: ["Swept the open — waiting for the reclaim close", "ok"],
  confirmed_awaiting_bar: ["Reclaim confirmed — entry on the next bar", "ok"],
  signal: ["Signal live", "ok"],
  already_traded_today: ["Signal fired, but today is already traded", "mut"],
  risk_out_of_band: ["Signal rejected — stop distance outside the allowed band", "warn"],
  invalid_risk: ["Signal rejected — non-positive risk", "warn"],
  in_trade: ["In a trade", "ok"],
  flat: ["Flat", "mut"],
  market_closed: ["Market closed", "mut"],
  signal_stale: ["Setup missed - fired while the desk was down", "warn"],
};

function buildForm(el, c, magic) {
  el.innerHTML = `
  <div class="banner danger"><div class="banner-body">
    <b>This strategy did not pass its own backtest.</b> PO3 on gold returned
    PF 1.233 over 2024-07 to 2026-06, but it <b>failed both null tests</b> —
    random entry timing scored the 91.7th percentile (z=1.50) and random
    direction the 81.3rd (z=0.91), and <b>both nulls were profitable on their
    own</b>. That means the backtest P&amp;L came from the payoff shape
    (moderate stop, 3R target, London window) and not from the PO3 logic.
    <br><br><b>The entire two-year result is one month.</b> March 2026 alone made
    +$72,016 while every other month of 2026 H1 combined lost -$32,949. Gold fell
    12.8% that month in a straight line and the 3R targets kept filling. Remove
    those 17 trades out of 366 and the backtest goes <b>+$71,032 to -$984, PF
    1.233 to 0.997</b>. The top 3 trades are over 90% of net in every year.
    Full writeup in <code>po3-gold/FINDINGS.md</code>.
    <br><br>It ships in <b>paper mode</b> for that reason: it is here to check
    whether live behaviour matches the research, not because the research
    endorsed it.</div></div>

  <div class="two-col">
    <div class="card">
      <div class="card-title">Master switch</div>
      <label class="chk"><input type="checkbox" id="p3-on" ${c.enabled ? "checked" : ""}>
        <span><b>Run the bot</b> — poll for signals</span></label>
      <div class="field">
        <label>Mode</label>
        <select id="p3-mode">
          <option value="paper" ${c.mode === "paper" ? "selected" : ""}>Paper — record only, send nothing</option>
          <option value="live" ${c.mode === "live" ? "selected" : ""}>Live — place real MT5 orders</option>
        </select>
        <div class="hint">Orders carry magic <b>${magic}</b>, so the desk's
          auto-manage leaves them alone.</div>
      </div>
      <label class="chk"><input type="checkbox" id="p3-real" ${c.allow_real_account ? "checked" : ""}>
        <span><b>Allow a non-demo account</b> — second lock</span></label>
      <div class="note">Live mode alone is not enough. With this off, the bot
        refuses to trade any login that is not a demo/sim account, so one
        mis-click cannot put real orders on the book.</div>
      <div class="note warn" id="p3-armed-note" style="display:none"></div>
    </div>

    <div class="card">
      <div class="card-title">Signal — right now</div>
      <div id="p3-signal"></div>
    </div>
  </div>

  <div class="two-col section-gap">
    <div class="card">
      <div class="card-title">Model windows <span class="mut">(UTC, not platform time)</span></div>
      <div class="field">
        <label>Symbol</label>
        <input type="text" id="p3-sym" value="${esc(c.symbol || "XAUUSD")}">
      </div>
      <div class="field">
        <label>Manipulation window ends (UTC hour)</label>
        <input type="number" id="p3-manip" min="2" max="23" step="1" value="${c.manip_end_utc}">
        <div class="hint">Window runs 01:00 → this. Backtest best was 09.</div>
      </div>
      <div class="field">
        <label>Force flat at (UTC hour)</label>
        <input type="number" id="p3-flat" min="1" max="23" step="1" value="${c.flat_hour_utc}">
      </div>
      <div class="note">The reference is the <b>00:00 UTC</b> daily open. Your
        platform runs UTC+3, so these hours are deliberately not platform time —
        the bot converts using the detected server offset shown below.</div>
    </div>

    <div class="card">
      <div class="card-title">Risk &amp; targets</div>
      <div class="field">
        <label>Stop buffer beyond the sweep extreme ($ of gold)</label>
        <input type="number" id="p3-buf" step="0.1" min="0" value="${c.sl_buf}">
      </div>
      <div class="field">
        <label>Target (R multiple)</label>
        <input type="number" id="p3-rr" step="0.5" min="0.5" value="${c.rr}">
        <div class="hint">Breakeven win rate at 3R is 25%. Backtest ran 36.1%.</div>
      </div>
      <div class="field">
        <label>Risk per trade ($ at a full stop-out)</label>
        <input type="number" id="p3-risk" step="25" min="1" value="${c.risk_usd}">
      </div>
      <div class="field">
        <label>Hard lot cap</label>
        <input type="number" id="p3-maxlots" step="0.01" min="0.01" value="${c.max_lots}">
      </div>
      <div class="field">
        <label>Skip the day if the stop is outside ($ of gold)</label>
        <div class="row">
          <input type="number" id="p3-minrisk" step="0.5" min="0" value="${c.min_risk}">
          <input type="number" id="p3-maxrisk" step="1" min="1" value="${c.max_risk}">
        </div>
        <div class="hint">Backtest average stop distance was $14.75.</div>
      </div>
    </div>
  </div>

  <div class="row section-gap">
    <button class="btn primary" id="p3-save">Save config</button>
    <button class="btn" id="p3-reset">Clear paper record</button>
    <span class="mut" id="p3-poll"></span>
  </div>

  <div class="card section-gap">
    <div class="card-title">Scorecard — live behaviour vs the research</div>
    <div id="p3-summary"></div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Trade record</div>
    <div id="p3-trades"></div>
  </div>`;

  $("#p3-save").onclick = save;
  $("#p3-reset").onclick = async () => {
    const r = await api.po3Reset();
    toast(`Cleared ${r.deleted} paper trades`);
    refresh();
  };
  $("#p3-mode").onchange = armedNote;
  $("#p3-real").onchange = armedNote;
  $("#p3-on").onchange = armedNote;
  built = true;
}

function armedNote() {
  const live = $("#p3-mode")?.value === "live";
  const on = $("#p3-on")?.checked;
  const real = $("#p3-real")?.checked;
  const n = $("#p3-armed-note");
  if (!n) return;
  if (live && on && real) {
    n.style.display = "";
    n.innerHTML = `<b>Both locks are open.</b> On save, this bot will place real
      orders on whatever account MT5 is attached to, using a strategy that failed
      its null tests. The desk's breach rules and kill switch still gate every
      order, but they are the last line, not a reason to arm this.`;
  } else if (live && on) {
    n.style.display = "";
    n.innerHTML = `Live mode is on, but the non-demo lock is still closed — the
      bot will trade a demo/sim login only and refuse anything else.`;
  } else {
    n.style.display = "none";
  }
}

function renderSignal(st, cfg) {
  const s = st.signal || {};
  const [label, cls] = STATE_LABEL[s.state] || [s.state || "unknown", "mut"];
  const rows = [];
  if (s.day_open != null) rows.push(["Daily open (00:00 UTC)", num(s.day_open, 2)]);
  if (s.side_pending) rows.push(["Pending side", s.side_pending.toUpperCase()]);
  if (s.side) rows.push(["Side", s.side.toUpperCase()]);
  if (s.sweep_extreme != null) rows.push(["Sweep extreme", num(s.sweep_extreme, 2)]);
  if (s.entry != null) rows.push(["Entry", num(s.entry, 2)]);
  if (s.sl != null) rows.push(["Stop", num(s.sl, 2)]);
  if (s.tp != null) rows.push(["Target", num(s.tp, 2)]);
  if (s.risk_price != null) rows.push(["Risk", "$" + num(s.risk_price, 2) + " of gold"]);

  $("#p3-signal").innerHTML = `
    <div class="stat-big ${cls}">${esc(label)}</div>
    ${s.detail ? `<div class="stat-sub">${esc(s.detail)}</div>` : ""}
    ${rows.length ? `<table class="kv">${rows.map(
      ([k, v]) => `<tr><td class="mut">${esc(k)}</td><td><b>${esc(String(v))}</b></td></tr>`
    ).join("")}</table>` : ""}
    <div class="note">Server clock offset detected: <b>UTC${
      st.offset_h >= 0 ? "+" : ""}${st.offset_h ?? "?"}</b>. Bar stamps are
      converted before any window check.</div>
    ${st.blocked ? `<div class="note warn">Last block: ${esc(st.blocked)}</div>` : ""}
    ${st.last_error ? `<div class="note warn">Last error: ${esc(st.last_error)}</div>` : ""}`;
}

function renderSummary(sum) {
  const b = sum.backtest_reference || {};
  const row = (name, s) => {
    if (!s || !s.n) return `<tr><td>${name}</td><td colspan="5" class="mut">no trades yet</td></tr>`;
    return `<tr>
      <td><b>${name}</b></td>
      <td>${s.n}</td>
      <td>${num(s.win_pct, 1)}%</td>
      <td>${s.PF == null ? "—" : num(s.PF, 3)}</td>
      <td class="${pnlClass(s.net_R)}">${num(s.net_R, 2)}R</td>
      <td class="${pnlClass(s.net_per_lot)}">${money(s.net_per_lot, { sign: true })}</td>
    </tr>`;
  };
  $("#p3-summary").innerHTML = `
    <table class="tbl">
      <thead><tr><th>Source</th><th>Trades</th><th>Win%</th><th>PF</th>
        <th>Net R</th><th>Net $/lot</th></tr></thead>
      <tbody>
        ${row("Paper", sum.paper)}
        ${row("Live", sum.live)}
        <tr class="mut"><td><b>Backtest</b></td><td>${b.n}</td>
          <td>${num(b.win_pct, 1)}%</td><td>${num(b.PF, 3)}</td>
          <td colspan="2">${esc(b.verdict || "")}</td></tr>
      </tbody>
    </table>
    <div class="note">A paper PF meaningfully below the backtest's 1.233 is the
      expected outcome, not a bug — the null tests said this edge is not
      distinguishable from random entry. Expect long flat or negative stretches
      punctuated by one big trending month - that is the shape of the backtest
      too, so neither a bad quarter nor a good month tells you much.</div>`;
}

function renderTrades(trades) {
  if (!trades.length) {
    $("#p3-trades").innerHTML = `<div class="mut">No trades recorded yet.</div>`;
    return;
  }
  $("#p3-trades").innerHTML = `
    <table class="tbl">
      <thead><tr><th>Day</th><th>Mode</th><th>Side</th><th>Lots</th><th>Entry</th>
        <th>Stop</th><th>Target</th><th>Exit</th><th>Why</th><th>R</th>
        <th>$/lot</th><th>$</th></tr></thead>
      <tbody>${trades.map((t) => `<tr>
        <td>${esc(t.day)}</td>
        <td><span class="pill ${t.mode === "live" ? "danger" : ""}">${esc(t.mode)}</span></td>
        <td>${esc((t.side || "").toUpperCase())}</td>
        <td>${num(t.lots, 2)}</td>
        <td>${num(t.entry, 2)}</td>
        <td>${num(t.sl, 2)}</td>
        <td>${num(t.tp, 2)}</td>
        <td>${t.exit == null ? `<span class="mut">open</span>` : num(t.exit, 2)}</td>
        <td class="mut">${esc(t.reason || "")}</td>
        <td class="${pnlClass(t.r)}">${t.r == null ? "" : num(t.r, 2) + "R"}</td>
        <td class="${pnlClass(t.pnl_per_lot)}">${t.pnl_per_lot == null ? "" : money(t.pnl_per_lot, { sign: true })}</td>
        <td class="${pnlClass(t.pnl_usd)}">${t.pnl_usd == null ? "" : money(t.pnl_usd, { sign: true })}</td>
      </tr>`).join("")}</tbody>
    </table>`;
}

async function save() {
  const partial = {
    enabled: $("#p3-on").checked,
    mode: $("#p3-mode").value,
    allow_real_account: $("#p3-real").checked,
    symbol: $("#p3-sym").value.trim() || "XAUUSD",
    manip_end_utc: +$("#p3-manip").value,
    flat_hour_utc: +$("#p3-flat").value,
    sl_buf: +$("#p3-buf").value,
    rr: +$("#p3-rr").value,
    risk_usd: +$("#p3-risk").value,
    max_lots: +$("#p3-maxlots").value,
    min_risk: +$("#p3-minrisk").value,
    max_risk: +$("#p3-maxrisk").value,
  };
  if (partial.enabled && partial.mode === "live" && partial.allow_real_account) {
    if (!confirm(
      "Both locks are open.\n\nThis bot will place REAL orders using a strategy " +
      "that failed its null tests (91.7th and 81.3rd percentile vs random entry).\n\n" +
      "Continue?")) return;
  }
  await api.po3Config(partial);
  toast("PO3 config saved");
  refresh();
}

async function refresh() {
  try {
    const [s, t] = await Promise.all([api.po3(), api.po3Trades(200)]);
    if (!built) buildForm($("#view-po3"), s.config, s.magic);
    renderSignal(s.status, s.config);
    renderSummary(s.summary);
    renderTrades(t.trades);
    $("#p3-poll").textContent = s.status.last_poll
      ? `last poll ${fmtTime(s.status.last_poll)}` : "not polled yet";
    armedNote();
  } catch (e) {
    toast(e.message, "err");
  }
}

export function render(el) {
  if (!built) el.innerHTML = `<div class="mut">Loading…</div>`;
  refresh();
  clearInterval(timer);
  timer = setInterval(refresh, 10000);
}

export function teardown() {
  clearInterval(timer);
  timer = null;
}
