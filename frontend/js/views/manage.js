// Automated trade management: R targets, break-even, trailing, cash-out.
// The form is built once; only the live positions table is patched each tick,
// so a half-typed number is never wiped by a websocket update.
import { $, $$, money, num, esc, toast } from "../util.js";
import { api } from "../api.js";

let built = false;
let cfgCache = null;

const TF = ["M1", "M5", "M15", "M30", "H1", "H4"];

function targetRow(t, i) {
  return `<tr>
    <td><label class="chk" style="margin:0">
      <input type="checkbox" class="t-on" data-i="${i}" ${t.enabled ? "checked" : ""}>
      <span><b>${esc(t.label)}</b></span></label></td>
    <td><input type="number" class="mini t-r" data-i="${i}" step="0.1" min="0.1" value="${t.r}"></td>
    <td><input type="number" class="mini t-pct" data-i="${i}" step="5" min="1" max="100" value="${t.close_pct}"></td>
    <td class="mut">${t.close_pct >= 100 ? "closes the trade" : "leaves a runner"}</td>
  </tr>`;
}

function buildForm(el, cfg, magic) {
  cfgCache = cfg;
  el.innerHTML = `
  <div class="banner warning"><div class="banner-body">What this repo's own
    backtests found: on gold, <b>vp-algo</b> scored PF 2.00 with break-even + a
    50% partial at 1R + a 3R runner, while <b>every trailing variant tested
    landed 1.67–1.88</b>. The <b>xau-scalper</b> study found scale-out was
    net-negative outright, with only pyramiding positive. Partial exits and
    trails cut the right tail as well as the left — treat these as things to
    test on your own trades, not upgrades.</div></div>

  <div class="two-col">
    <div class="card">
      <div class="card-title">Master switch</div>
      <label class="chk"><input type="checkbox" id="mg-on" ${cfg.enabled ? "checked" : ""}>
        <span><b>Enable auto-management</b></span></label>
      <label class="chk"><input type="checkbox" id="mg-dry" ${cfg.dry_run ? "checked" : ""}>
        <span><b>Dry run</b> — log what would fire, execute nothing</span></label>
      <div class="note">Only <b>manual</b> trades and this dashboard's own
        (magic ${magic}) are managed. Every bot magic in your ignore list is
        left alone — including <b>563001 (vp-algo)</b>, which shares this
        terminal and whose backtest rejects trailing.</div>
      <div class="note warn" id="mg-live-note" style="display:none"></div>
    </div>

    <div class="card">
      <div class="card-title">Cash out — close everything at a $ profit</div>
      <div class="chip-row">
        <button class="chip" data-cash="200">$200+</button>
        <button class="chip" data-cash="500">$500+</button>
        <button class="chip" data-cash="1000">$1000+</button>
      </div>
      <label class="chk"><input type="checkbox" id="co-on" ${cfg.cash_out.enabled ? "checked" : ""}>
        <span>Enabled</span></label>
      <div class="field">
        <label>Close the position once floating profit reaches ($)</label>
        <input type="number" id="co-amt" step="50" min="1" value="${cfg.cash_out.amount}">
        <div class="hint">Ignores structure entirely — this is the "take the money" button</div>
      </div>
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Take profit at an R multiple</div>
    <div class="stat-sub" style="margin-bottom:10px">
      1R = the distance from your entry to your <b>initial</b> stop, in dollars.
      So 1:2 means the trade is up twice what it was risking. Needs a stop —
      a position that never had one has no R and these rules stay silent.
    </div>
    <div class="table-wrap"><table>
      <thead><tr><th>Target</th><th>R multiple</th><th>% to close</th><th></th></tr></thead>
      <tbody>${cfg.targets.map(targetRow).join("")}</tbody>
    </table></div>
  </div>

  <div class="two-col section-gap">
    <div class="card">
      <div class="card-title">Break even</div>
      <label class="chk"><input type="checkbox" id="be-on" ${cfg.break_even.enabled ? "checked" : ""}>
        <span>Move the stop to entry once the trade is up N R</span></label>
      <div class="form-grid" style="margin-top:8px">
        <div class="field">
          <label>Trigger (R)</label>
          <input type="number" id="be-trig" step="0.1" min="0.1" value="${cfg.break_even.trigger_r}">
        </div>
        <div class="field">
          <label>Park it at (R past entry)</label>
          <input type="number" id="be-off" step="0.05" min="0" value="${cfg.break_even.offset_r}">
          <div class="hint">a little past entry covers spread + commission</div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-title">Trailing stop</div>
      <label class="chk"><input type="checkbox" id="tr-on" ${cfg.trail.enabled ? "checked" : ""}>
        <span>Ratchet the stop as price moves your way</span></label>
      <div class="field" style="margin-top:8px">
        <label>Mode</label>
        <select id="tr-mode">
          <option value="candle" ${cfg.trail.mode === "candle" ? "selected" : ""}>Candle to candle (c2c)</option>
          <option value="r_step" ${cfg.trail.mode === "r_step" ? "selected" : ""}>Fixed R behind the high</option>
          <option value="r_ladder" ${cfg.trail.mode === "r_ladder" ? "selected" : ""}>R ladder — BE at 1R, then lock 1R per step</option>
          <option value="atr" ${cfg.trail.mode === "atr" ? "selected" : ""}>ATR multiple</option>
        </select>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>Timeframe</label>
          <select id="tr-tf">${TF.map((t) =>
            `<option ${cfg.trail.timeframe === t ? "selected" : ""}>${t}</option>`).join("")}</select>
        </div>
        <div class="field">
          <label>Start trailing after (R)</label>
          <input type="number" id="tr-start" step="0.1" min="0" value="${cfg.trail.start_r}">
        </div>
        <div class="field" data-mode="candle">
          <label>Buffer (points past the wick)</label>
          <input type="number" id="tr-buf" step="5" min="0" value="${cfg.trail.buffer_points}">
        </div>
        <div class="field" data-mode="r_ladder">
          <label>Step size (R)</label>
          <input type="number" id="tr-step" step="0.5" min="0.5" value="${cfg.trail.step_r ?? 1}">
          <div class="hint">stop moves only when a whole step is crossed</div></div>
        <div class="field" data-mode="r_ladder">
          <label>Lag behind the rung (R)</label>
          <input type="number" id="tr-lag" step="0.5" min="0" value="${cfg.trail.lag_r ?? 1}">
          <div class="hint">1 = at 3R lock 2R; at 2R lock 1R; at 1R lock entry</div></div>
        <div class="field" data-mode="r_step">
          <label>Distance (R)</label>
          <input type="number" id="tr-dist" step="0.1" min="0.1" value="${cfg.trail.distance_r}">
        </div>
        <div class="field" data-mode="atr">
          <label>ATR period</label>
          <input type="number" id="tr-ap" step="1" min="2" value="${cfg.trail.atr_period}">
        </div>
        <div class="field" data-mode="atr">
          <label>ATR multiple</label>
          <input type="number" id="tr-am" step="0.1" min="0.1" value="${cfg.trail.atr_mult}">
        </div>
      </div>
      <div class="note">c2c trails behind the last <b>closed</b> candle, never the
        one still forming — otherwise the stop moves on every tick and noise
        takes you out. A stop only ever moves toward profit.</div>
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Managed positions <span class="mut" id="mg-count"></span></div>
    <div id="mg-positions"><div class="empty-note">waiting…</div></div>
  </div>

  <button class="btn primary" id="mg-save" style="margin-top:12px">Save settings</button>`;

  syncModeFields(el);
  wire(el);
}

function syncModeFields(el) {
  const mode = $("#tr-mode", el)?.value;
  $$("[data-mode]", el).forEach((f) => {
    f.style.display = f.dataset.mode === mode ? "" : "none";
  });
}

function positionsTable(mg) {
  const rows = mg?.positions || [];
  if (!rows.length) {
    return `<div class="empty-note">No positions in scope. Bot trades are
      excluded by design — see the ignore list in Risk Rules.</div>`;
  }
  return `<div class="table-wrap"><table>
    <thead><tr><th>Symbol</th><th>Side</th><th class="r">Lots</th>
      <th class="r">Initial SL</th><th class="r">1R</th><th class="r">Now</th>
      <th class="r">P&amp;L</th><th>Done</th><th>Next action</th></tr></thead>
    <tbody>${rows.map((p) => `<tr>
      <td><b>${esc(p.symbol)}</b></td>
      <td><span class="side-badge ${p.side}">${esc(p.side)}</span></td>
      <td class="r mono">${num(p.volume)}</td>
      <td class="r mono ${p.initial_sl ? "" : "neg"}">${p.initial_sl || "none ⚠"}</td>
      <td class="r mono">${p.risk_money ? money(p.risk_money) : "—"}</td>
      <td class="r mono ${p.r_now > 0 ? "pos" : p.r_now < 0 ? "neg" : "mut"}">${
        p.r_now === null || p.r_now === undefined ? "—" : p.r_now.toFixed(2) + "R"}</td>
      <td class="r mono ${p.pnl > 0 ? "pos" : p.pnl < 0 ? "neg" : "mut"}">${money(p.pnl, { sign: true })}</td>
      <td class="mut">${p.fired.length ? p.fired.map(esc).join(", ") : "—"}${
        p.be_done ? `${p.fired.length ? " · " : ""}BE` : ""}</td>
      <td>${p.pending.length
        ? p.pending.map((a) => `<span class="pending-act">${esc(a.reason)}</span>`).join("<br>")
        : `<span class="mut">nothing pending</span>`}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

function wire(el) {
  $("#tr-mode", el).onchange = () => syncModeFields(el);

  $$("[data-cash]", el).forEach((b) => {
    b.onclick = () => {
      $("#co-amt", el).value = b.dataset.cash;
      $("#co-on", el).checked = true;
    };
  });

  $("#mg-save", el).onclick = async () => {
    const targets = cfgCache.targets.map((t, i) => ({
      label: t.label,
      r: Number($(`.t-r[data-i="${i}"]`, el).value) || t.r,
      close_pct: Number($(`.t-pct[data-i="${i}"]`, el).value) || 100,
      enabled: $(`.t-on[data-i="${i}"]`, el).checked,
    }));
    const body = {
      manage: {
        enabled: $("#mg-on", el).checked,
        dry_run: $("#mg-dry", el).checked,
        targets,
        break_even: {
          enabled: $("#be-on", el).checked,
          trigger_r: Number($("#be-trig", el).value) || 1,
          offset_r: Number($("#be-off", el).value) || 0,
        },
        trail: {
          enabled: $("#tr-on", el).checked,
          mode: $("#tr-mode", el).value,
          timeframe: $("#tr-tf", el).value,
          buffer_points: Number($("#tr-buf", el).value) || 0,
          distance_r: Number($("#tr-dist", el).value) || 1,
          step_r: Number($("#tr-step", el)?.value) || 1,
          lag_r: $("#tr-lag", el) ? Number($("#tr-lag", el).value) : 1,
          atr_period: Number($("#tr-ap", el).value) || 14,
          atr_mult: Number($("#tr-am", el).value) || 2,
          start_r: Number($("#tr-start", el).value) || 0,
        },
        cash_out: {
          enabled: $("#co-on", el).checked,
          amount: Number($("#co-amt", el).value) || 0,
        },
      },
    };
    if (body.manage.enabled && !body.manage.dry_run
        && !confirm("Auto-management will place real close and stop-modify "
          + "orders on this account.\n\nContinue?")) return;
    try {
      const merged = await api.saveSettings(body);
      cfgCache = merged.manage;
      toast(body.manage.enabled
        ? (body.manage.dry_run ? "Saved — running in dry run." : "Saved — LIVE.")
        : "Saved — auto-management off.", "ok");
    } catch (e) {
      toast(e.message, "err");
    }
  };
}

export async function render(el, live) {
  if (!built || !$("#mg-save", el)) {
    let cfg, magic;
    try {
      const s = await api.settings();
      cfg = s.manage;
      magic = (await api.manage()).dashboard_magic;
    } catch (e) {
      el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`;
      return;
    }
    buildForm(el, cfg, magic);
    built = true;
  }

  const mg = live?.manage;
  const host = $("#mg-positions", el);
  if (host && mg) {
    const html = positionsTable(mg);
    if (host.dataset.h !== html) { host.innerHTML = html; host.dataset.h = html; }
    $("#mg-count", el).textContent = mg.enabled
      ? (mg.dry_run ? "· dry run, nothing is executed" : "· LIVE, orders are being sent")
      : "· auto-management is off";
  }
  const note = $("#mg-live-note", el);
  if (note && live?.live_guard) {
    note.style.display = "";
    note.textContent = "Real account without ALLOW_LIVE_TRADING — auto-manage "
      + "is forced into dry run and will not close or move anything.";
  }
}

export function teardown() {
  built = false;
}
