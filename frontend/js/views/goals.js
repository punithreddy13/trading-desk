import { $, esc, toast } from "../util.js";
import { api } from "../api.js";

export async function render(el) {
  let s;
  try { s = await api.settings(); }
  catch (e) { el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`; return; }

  el.innerHTML = `
  <div class="two-col">
    <div class="card">
      <div class="card-title">Profit goals (USD)</div>
      <div class="form-grid">
        <div class="field"><label>Daily goal $</label>
          <input id="g-daily" type="number" step="1" min="0" value="${s.goals.daily ?? ""}"></div>
        <div class="field"><label>Weekly goal $</label>
          <input id="g-weekly" type="number" step="5" min="0" value="${s.goals.weekly ?? ""}"></div>
        <div class="field"><label>Monthly goal $</label>
          <input id="g-monthly" type="number" step="10" min="0" value="${s.goals.monthly ?? ""}"></div>
      </div>
      <div class="switch-row">
        <div>
          <div class="sw-label">Lock mode after daily goal</div>
          <div class="sw-desc">once today's P&amp;L reaches the daily goal, the dashboard hard-blocks new trades
            (otherwise it only shows the "stop trading" recommendation)</div>
        </div>
        <label class="switch"><input type="checkbox" id="g-lock" ${s.lock_on_goal ? "checked" : ""}><span class="track"></span></label>
      </div>
    </div>

    <div class="card">
      <div class="card-title">Starting balance / P&amp;L baseline</div>
      <div class="field">
        <label>Baseline source</label>
        <select id="g-mode">
          <option value="auto" ${s.starting_balance_mode === "auto" ? "selected" : ""}>
            auto — detect latest deposit from account history</option>
          <option value="manual" ${s.starting_balance_mode === "manual" ? "selected" : ""}>
            manual — I set the starting balance myself</option>
        </select>
      </div>
      <div class="field">
        <label>Manual starting balance $</label>
        <input id="g-manual" type="number" step="1" min="0" value="${s.starting_balance_manual ?? ""}">
        <div class="hint">used only when source is "manual". Example: deposit $100, balance $135 ⇒ dashboard shows +$35 / +35%.</div>
      </div>
    </div>
  </div>
  <div style="margin-top:14px"><button class="btn primary" id="save-goals">save goals</button></div>`;

  $("#save-goals", el).onclick = async () => {
    try {
      await api.saveSettings({
        goals: {
          daily: parseFloat($("#g-daily", el).value) || 0,
          weekly: parseFloat($("#g-weekly", el).value) || 0,
          monthly: parseFloat($("#g-monthly", el).value) || 0,
        },
        lock_on_goal: $("#g-lock", el).checked,
        starting_balance_mode: $("#g-mode", el).value,
        starting_balance_manual: parseFloat($("#g-manual", el).value) || 0,
      });
      toast("goals saved", "ok");
    } catch (e) { toast(`save failed: ${e.message}`, "err"); }
  };
}
