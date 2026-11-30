// EMA 9/15 crossover pullback bot.
import { $, $$, money, num, esc, fmtTime, toast } from "../util.js";
import { api } from "../api.js";

let timer = null;
let cfg = null;

function field(label, key, val, hint = "", step = "any") {
  return `<div class="field">
    <label>${label}</label>
    <input type="number" step="${step}" data-k="${key}" value="${val}">
    ${hint ? `<div class="hint">${hint}</div>` : ""}
  </div>`;
}

function signalCard(sym, s) {
  if (!s) return "";
  if (s.state) {
    return `<div class="ema-sig"><div class="es-sym">${esc(sym)}</div>
      <div class="mut">${esc(s.state)}${s.age_min ? ` — last bar ${num(s.age_min, 0)} min old` : ""}</div></div>`;
  }
  const dir = s.direction;
  return `<div class="ema-sig ${dir ? (dir === "LONG" ? "long" : "short") : ""}">
    <div class="es-head">
      <span class="es-sym">${esc(sym)}</span>
      ${dir ? `<span class="side-badge ${dir === "LONG" ? "buy" : "sell"}">${esc(dir)}</span>`
            : `<span class="mut">no setup</span>`}
    </div>
    <div class="es-grid">
      <div><span class="fact-k">EMA9</span> <b>${num(s.ema_fast, 3)}</b></div>
      <div><span class="fact-k">EMA15</span> <b>${num(s.ema_slow, 3)}</b></div>
      <div><span class="fact-k">Regime</span>
        <b class="${s.regime === "long" ? "pos" : "neg"}">${esc(s.regime || "—")}</b></div>
      <div><span class="fact-k">Angle</span>
        <b class="${Math.abs(s.angle) >= 30 ? "pos" : "mut"}">${num(s.angle, 0)}°</b></div>
      <div><span class="fact-k">Body</span> <b>${num(s.body_frac, 2)}</b></div>
      <div><span class="fact-k">ATR</span> <b>${num(s.atr, 3)}</b></div>
    </div>
    ${dir ? `<div class="es-plan">
        entry ${num(s.ref_entry, 3)} · SL ${num(s.sl, 3)} · TP ${num(s.tp, 3)}
        <span class="mut">(${esc(s.reason || "")})</span></div>`
      : `<div class="es-block">${esc(s.blocked || "waiting")}</div>`}
  </div>`;
}

function tradesTable(rows) {
  if (!rows?.length) return `<div class="empty-note">no trades recorded yet</div>`;
  return `<div class="table-wrap"><table>
    <thead><tr><th>When</th><th>Mode</th><th>Symbol</th><th>Side</th>
      <th class="r">Lots</th><th class="r">Entry</th><th class="r">SL</th>
      <th class="r">TP</th><th class="r">Angle</th><th class="r">P&amp;L</th>
      <th>Status</th></tr></thead>
    <tbody>${rows.map((t) => `<tr>
      <td class="mut">${t.entry_ts ? esc(fmtTime(t.entry_ts)) : "—"}</td>
      <td><span class="src-badge ${t.mode === "live" ? "bot" : ""}">${esc(t.mode)}</span></td>
      <td><b>${esc(t.symbol)}</b></td>
      <td><span class="side-badge ${t.side}">${esc(t.side)}</span></td>
      <td class="r mono">${num(t.lots)}</td>
      <td class="r mono">${num(t.entry, 3)}</td>
      <td class="r mono">${num(t.sl, 3)}</td>
      <td class="r mono">${num(t.tp, 3)}</td>
      <td class="r mono">${t.angle === null ? "—" : num(t.angle, 0) + "°"}</td>
      <td class="r mono ${(t.pnl_usd || 0) > 0 ? "pos" : (t.pnl_usd || 0) < 0 ? "neg" : "mut"}">${
        t.pnl_usd === null || t.pnl_usd === undefined ? "—" : money(t.pnl_usd, { sign: true })}</td>
      <td class="${t.status === "open" ? "" : "mut"}">${esc(t.status)}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

async function load(el) {
  let d, tr;
  try {
    d = await api.ema();
    tr = (await api.emaTrades()).trades;
  } catch (e) {
    el.innerHTML = `<div class="banner danger"><div class="banner-body">${esc(e.message)}</div></div>`;
    return;
  }
  cfg = d.config;
  const sigs = d.status?.signals || {};
  const sum = d.summary || {};

  el.innerHTML = `
  <div class="banner warning"><div class="banner-body">
    This is a port of <code>Downloads/ema-cross-algo</code>, verified
    <b>signal-for-signal identical</b> to the original (same EMA seeding, same
    Wilder ATR, same 20 entry signals over a 280-bar walk, zero mismatches).
    That project is recorded as <b>demo-only with a thin edge</b> — it ships
    disabled and in paper mode for that reason.</div></div>

  <div class="two-col">
    <div class="card">
      <div class="card-title">Master switch</div>
      <label class="chk"><input type="checkbox" data-k="enabled" ${cfg.enabled ? "checked" : ""}>
        <span><b>Run the bot</b> — poll for EMA 9/15 setups</span></label>
      <div class="field" style="margin-top:8px">
        <label>Mode</label>
        <select data-k="mode">
          <option value="paper" ${cfg.mode === "paper" ? "selected" : ""}>Paper — record only, send nothing</option>
          <option value="live" ${cfg.mode === "live" ? "selected" : ""}>Live — place real orders</option>
        </select>
        <div class="hint">Orders carry magic ${d.magic}, so this desk's auto-manage leaves them alone.</div>
      </div>
      <label class="chk"><input type="checkbox" data-k="allow_real_account" ${cfg.allow_real_account ? "checked" : ""}>
        <span><b>Allow a non-demo account</b> — second lock</span></label>
      <div class="note">Live mode alone is not enough. With this off the bot
        refuses any login that is not a demo/sim account, so one mis-click
        cannot put real orders on the book.</div>
      ${d.status?.last_error ? `<div class="banner danger" style="margin-top:10px">
        <div class="banner-body">${esc(d.status.last_error)}</div></div>` : ""}
    </div>

    <div class="card">
      <div class="card-title">Signal — right now</div>
      ${Object.keys(sigs).length
        ? Object.entries(sigs).map(([k, v]) => signalCard(k, v)).join("")
        : `<div class="empty-note">bot is off — enable it to start polling</div>`}
      <div class="stat-sub" style="margin-top:8px">last poll ${
        d.status?.last_poll ? esc(fmtTime(d.status.last_poll)) : "never"}</div>
    </div>
  </div>

  <div class="two-col section-gap">
    <div class="card">
      <div class="card-title">Strategy — the reel's rules</div>
      <div class="form-grid">
        <div class="field"><label>Symbols</label>
          <input data-k="symbols" value="${esc(cfg.symbols)}">
          <div class="hint">comma separated; resolved to broker names</div></div>
        <div class="field"><label>Timeframe</label>
          <select data-k="timeframe">${["M1","M5","M15","M30","H1","H4"].map((t) =>
            `<option ${cfg.timeframe === t ? "selected" : ""}>${t}</option>`).join("")}</select></div>
        ${field("Fast EMA", "ema_fast", cfg.ema_fast, "the 9", "1")}
        ${field("Slow EMA", "ema_slow", cfg.ema_slow, "the 15", "1")}
        ${field("Minimum angle (°)", "angle_min", cfg.angle_min, "the reel's >30 degrees")}
        ${field("Angle scale", "angle_scale", cfg.angle_scale, "chart height-per-bar in ATR")}
        ${field("Pullback lookback (bars)", "pullback_k", cfg.pullback_k, "", "1")}
        ${field("Touch tolerance (ATR)", "touch_tol", cfg.touch_tol, "how close counts as a touch")}
        ${field("Minimum body fraction", "body_min", cfg.body_min, "strength of the trigger candle")}
      </div>
      <div class="note">A chart's <b>visual</b> angle depends on axis scaling, so
        "30°" is not measurable as drawn. The angle here is
        <code>atan(EMA slope per bar ÷ (ATR × scale))</code> — the only
        scale-free reading of steepness. At scale 0.26 that maps to the fast EMA
        climbing about 0.15 ATR per bar.</div>
    </div>

    <div class="card">
      <div class="card-title">Risk &amp; targets</div>
      <div class="form-grid">
        ${field("Stop buffer (ATR beyond the swing)", "sl_buf", cfg.sl_buf)}
        ${field("Reward:risk", "rr", cfg.rr, "2.0 = the reel's 1:2")}
        ${field("Risk per trade ($ at a full stop-out)", "risk_usd", cfg.risk_usd)}
        ${field("Hard lot cap", "max_lots", cfg.max_lots)}
        ${field("Skip if the stop is wider than (× ATR)", "max_risk_atr", cfg.max_risk_atr)}
        ${field("Poll interval (sec)", "poll_sec", cfg.poll_sec, "", "1")}
      </div>
      <div class="note">Lot size comes from <code>order_calc_profit</code>, so a
        stop-out costs about the risk you set — never from tick value, which this
        broker family reports 100× wrong on gold.</div>
    </div>
  </div>

  <div style="margin-top:12px">
    <button class="btn primary" id="ema-save">Save config</button>
  </div>

  <div class="card section-gap">
    <div class="card-title">Scorecard${sum.trades ? ` — ${sum.trades} closed` : ""}</div>
    ${sum.trades ? `<div class="grid stats-grid">
      <div class="stat"><div class="stat-label">Trades</div><div class="stat-value">${sum.trades}</div></div>
      <div class="stat"><div class="stat-label">Win rate</div><div class="stat-value">${num(sum.win_rate, 1)}%</div></div>
      <div class="stat"><div class="stat-label">Net</div>
        <div class="stat-value ${sum.net_usd > 0 ? "pos" : "neg"}">${money(sum.net_usd, { sign: true })}</div></div>
      <div class="stat"><div class="stat-label">Net R</div>
        <div class="stat-value ${sum.net_r > 0 ? "pos" : "neg"}">${num(sum.net_r, 2)}R</div></div>
      <div class="stat"><div class="stat-label">Profit factor</div>
        <div class="stat-value ${sum.profit_factor >= 1 ? "pos" : "neg"}">${
          sum.profit_factor === null ? "∞" : num(sum.profit_factor, 2)}</div></div>
    </div>` : `<div class="empty-note">nothing closed yet — the scorecard fills as trades complete</div>`}
  </div>

  <div class="card section-gap">
    <div class="card-title">Trade record</div>
    ${tradesTable(tr)}
  </div>`;

  $("#ema-save", el).onclick = async () => {
    const patch = {};
    $$("[data-k]", el).forEach((n) => {
      const k = n.dataset.k;
      patch[k] = n.type === "checkbox" ? n.checked
        : n.type === "number" ? Number(n.value)
          : n.value;
    });
    if (patch.enabled && patch.mode === "live"
        && !confirm("Live mode will place REAL orders on the connected account.\n\nContinue?")) return;
    try {
      await api.emaConfig(patch);
      toast(patch.enabled
        ? (patch.mode === "live" ? "Saved — LIVE." : "Saved — running in paper.")
        : "Saved — bot off.", "ok");
      load(el);
    } catch (e) {
      toast(e.message, "err");
    }
  };
}

export async function render(el) {
  await load(el);
  clearInterval(timer);
  timer = setInterval(() => {
    if (!document.querySelector("#view-ema")?.classList.contains("hidden")) load(el);
  }, 20000);
}

export function teardown() {
  clearInterval(timer);
  timer = null;
}
