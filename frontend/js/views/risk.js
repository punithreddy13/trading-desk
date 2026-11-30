import { $, $$, esc, toast } from "../util.js";
import { api } from "../api.js";
import { state } from "../store.js";

// The money limits are stored and checked in the ACCOUNT's currency (risk.py compares them
// with MT5's P&L as is). On an Exness cent account that is US cents: 300 there = $3. The
// page used to say "$" everywhere, so label them with the real unit and show the dollars.
const UNIT = { USD: "$", USC: "¢", EUR: "€", GBP: "£", JPY: "¥", AUD: "A$", CAD: "C$" };
async function acctCurrency() {
  let c = state.live?.account?.currency;
  if (!c) { try { c = (await api.overview())?.account?.currency; } catch { /* falls back to USD */ } }
  return c || "USD";
}

function numField(id, label, value, hint = "", step = "0.01") {
  return `<div class="field">
    <label>${label}</label>
    <input id="${id}" type="number" step="${step}" min="0" value="${value ?? ""}">
    ${hint ? `<div class="hint">${hint}</div>` : ""}
  </div>`;
}

function switchRow(id, label, desc, checked) {
  return `<div class="switch-row">
    <div><div class="sw-label">${label}</div><div class="sw-desc">${desc}</div></div>
    <label class="switch"><input type="checkbox" id="${id}" ${checked ? "checked" : ""}><span class="track"></span></label>
  </div>`;
}

export async function render(el) {
  let s;
  try { s = await api.settings(); }
  catch (e) { el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`; return; }
  const r = s.risk, ac = s.autoclose;
  const cur = await acctCurrency();
  const cent = cur === "USC";
  const unit = UNIT[cur] || cur + " ";
  const amt = (v) => (cent ? `${v || 0}¢ = $${((v || 0) / 100).toFixed(2)}` : `${unit}${v || "—"}`);
  const centHint = (id, v) => (cent ? ` · <b data-cent-for="${id}">${amt(v)}</b>` : "");

  const symRows = Object.entries(r.symbol_rules || {}).map(([prefix, rule], i) => `
    <tr data-sym-row>
      <td><input class="sym-prefix" value="${esc(prefix)}" style="width:110px"></td>
      <td><input class="sym-label" value="${esc(rule.label || "")}" style="width:110px"></td>
      <td><input class="sym-cap" type="number" step="0.001" min="0"
                 value="${rule.max_lot_per_100_balance ?? ""}" style="width:90px"></td>
      <td><button class="btn sm danger-ghost" data-del-sym>✕</button></td>
    </tr>`).join("");

  el.innerHTML = `
  <div class="two-col">
    <div class="card">
      <div class="card-title">Loss &amp; size limits (${cent ? "US cents: this is a cent account, 100 = $1" : esc(cur)})</div>
      <div class="form-grid">
        ${numField("r-daily-loss", `Max daily loss ${unit}`, r.max_daily_loss, `realized + floating; hit ⇒ no new trades${centHint("r-daily-loss", r.max_daily_loss)}`, "0.5")}
        ${numField("r-per-trade", `Max loss per trade ${unit}`, r.max_loss_per_trade, `also the auto-close trigger${centHint("r-per-trade", r.max_loss_per_trade)}`, "0.5")}
        ${numField("r-max-lot", "Max lot size", r.max_lot_size, "absolute cap per order")}
        ${numField("r-max-trades", "Max trades per day", r.max_trades_per_day, "", "1")}
        ${numField("r-max-lots-day", "Max total lots per day", r.max_lots_per_day)}
        ${numField("r-max-open", "Max open trades at once", r.max_open_trades, "", "1")}
        ${numField("r-revenge", "Revenge cooldown (min)", r.revenge_cooldown_min, "warn if entering this soon after a losing close", "1")}
        ${numField("r-escalation", "Lot escalation factor", r.lot_escalation_factor, "warn if lots > factor × today's average", "0.1")}
      </div>
      ${switchRow("r-require-sl", "Require stop loss", "block any order without an SL", r.require_stop_loss)}
      ${switchRow("r-block-loss", "Block after daily loss", "hard-disable new trades once the daily loss limit is hit", r.block_after_daily_loss)}
      ${switchRow("r-warn-goal", "Warn after goal", "warn on trading after the daily goal is reached", r.warn_after_goal)}
    </div>

    <div>
      <div class="card">
        <div class="card-title">High-risk symbol rules</div>
        <div class="stat-sub" style="margin-bottom:10px">
          Max lots per $100 of balance, matched by symbol prefix.
          Example: cap 0.01 ⇒ on a $100 account, 0.10 lots of XAUUSD is flagged
          as 10× over the safe cap and blocked.</div>
        <div class="table-wrap"><table id="sym-table">
          <thead><tr><th>Prefix</th><th>Label</th><th>Lots / $100</th><th></th></tr></thead>
          <tbody>${symRows}</tbody>
        </table></div>
        <button class="btn sm" id="add-sym" style="margin-top:10px">+ add symbol rule</button>
      </div>

      <div class="card section-gap">
        <div class="card-title">Auto-close safety</div>
        ${switchRow("ac-enabled", "Auto-close enabled",
          "close a position automatically when its floating loss breaches the per-trade max", ac.enabled)}
        ${switchRow("ac-close-all", "Close ALL at daily loss limit",
          "flatten every managed position when the daily loss limit is hit", ac.close_all_at_daily_loss)}
        ${switchRow("ac-include-bots", "Also close BOT trades at daily loss limit",
          "circuit breaker: when net daily loss is hit, flatten your bots too (overrides the ignored-magics protection). Bots may re-open on their next signal — it re-closes them each tick.",
          ac.include_bots_at_daily_loss)}
        ${switchRow("ac-close-newloss", "Auto-close new trades after daily loss limit",
          `hard stop: once your net daily loss hits max daily loss (${amt(r.max_daily_loss)}), any NEW position you open is closed immediately`,
          ac.close_new_after_daily_loss)}
        ${switchRow("ac-close-maxtrades", "Auto-close new trades after daily trade limit",
          `hard stop: once you hit max trades per day (${r.max_trades_per_day || "—"}), any NEW position you open is closed immediately`,
          ac.close_after_max_trades)}
        ${switchRow("ac-manual-only", "Manage manual + dashboard trades only",
          "ignore positions opened by your bots (recommended — magic list below is always ignored)", ac.manual_only)}
        <div class="field" style="margin-top:10px">
          <label>Ignored magic numbers (your bots)</label>
          <input id="ac-magics" value="${esc((ac.ignore_magics || []).join(", "))}">
          <div class="hint">comma separated — auto-close will never touch these</div>
        </div>
      </div>
    </div>
  </div>
  <div style="margin-top:14px"><button class="btn primary" id="save-risk">save risk rules</button></div>`;

  const addRow = () => {
    const tb = $("#sym-table tbody", el);
    const tr = document.createElement("tr");
    tr.setAttribute("data-sym-row", "");
    tr.innerHTML = `
      <td><input class="sym-prefix" placeholder="XAUUSD" style="width:110px"></td>
      <td><input class="sym-label" placeholder="Gold" style="width:110px"></td>
      <td><input class="sym-cap" type="number" step="0.001" min="0" placeholder="0.01" style="width:90px"></td>
      <td><button class="btn sm danger-ghost" data-del-sym>✕</button></td>`;
    tb.appendChild(tr);
    wireDel();
  };
  const wireDel = () => $$("[data-del-sym]", el).forEach((b) => {
    b.onclick = () => b.closest("tr").remove();
  });
  $("#add-sym", el).onclick = addRow;
  wireDel();
  // cent accounts: keep the "= $x.xx" next to a money limit in step with what is typed
  $$("[data-cent-for]", el).forEach((b) => {
    const inp = $("#" + b.dataset.centFor, el);
    inp.oninput = () => { b.textContent = amt(parseFloat(inp.value) || 0); };
  });

  $("#save-risk", el).onclick = async () => {
    const v = (id) => parseFloat($("#" + id, el).value) || 0;
    const symbol_rules = {};
    $$("[data-sym-row]", el).forEach((tr) => {
      const prefix = tr.querySelector(".sym-prefix").value.trim().toUpperCase();
      const cap = parseFloat(tr.querySelector(".sym-cap").value) || 0;
      if (prefix && cap > 0) {
        symbol_rules[prefix] = {
          max_lot_per_100_balance: cap,
          label: tr.querySelector(".sym-label").value.trim() || prefix,
        };
      }
    });
    const magics = $("#ac-magics", el).value.split(",")
      .map((x) => parseInt(x.trim(), 10)).filter((x) => !Number.isNaN(x));
    try {
      await api.saveSettings({
        risk: {
          max_daily_loss: v("r-daily-loss"),
          max_loss_per_trade: v("r-per-trade"),
          max_lot_size: v("r-max-lot"),
          max_trades_per_day: v("r-max-trades"),
          max_lots_per_day: v("r-max-lots-day"),
          max_open_trades: v("r-max-open"),
          revenge_cooldown_min: v("r-revenge"),
          lot_escalation_factor: v("r-escalation"),
          require_stop_loss: $("#r-require-sl", el).checked,
          block_after_daily_loss: $("#r-block-loss", el).checked,
          warn_after_goal: $("#r-warn-goal", el).checked,
          symbol_rules,
        },
        autoclose: {
          enabled: $("#ac-enabled", el).checked,
          close_all_at_daily_loss: $("#ac-close-all", el).checked,
          include_bots_at_daily_loss: $("#ac-include-bots", el).checked,
          close_new_after_daily_loss: $("#ac-close-newloss", el).checked,
          close_after_max_trades: $("#ac-close-maxtrades", el).checked,
          manual_only: $("#ac-manual-only", el).checked,
          ignore_magics: magics,
        },
      });
      toast("risk rules saved", "ok");
    } catch (e) { toast(`save failed: ${e.message}`, "err"); }
  };
}
