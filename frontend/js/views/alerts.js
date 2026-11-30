import { $, $$, esc } from "../util.js";
import { api } from "../api.js";

let filter = "";

const FILTERS = [
  ["", "all"],
  ["blocked_trade", "blocked trades"],
  ["auto_close", "auto-closes"],
  ["violation_after_loss_limit", "loss-limit violations"],
  ["revenge_trade", "revenge trades"],
  ["oversized_lot", "oversized lots"],
  ["trade_placed", "orders placed"],
  ["settings_changed", "settings"],
];

export async function render(el) {
  let data;
  try {
    data = await api.events(filter ? `?type=${filter}&limit=300` : "?limit=300");
  } catch (e) {
    el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`;
    return;
  }

  el.innerHTML = `
  <div class="card">
    <div class="card-title">Audit log
      <span style="text-transform:none;letter-spacing:0;font-weight:400">${data.events.length} events</span>
    </div>
    <div class="pill-row" style="margin-bottom:12px">
      ${FILTERS.map(([val, label]) =>
        `<span class="pill ${filter === val ? "active" : ""}" data-filter="${val}">${label}</span>`).join("")}
    </div>
    <div>
      ${data.events.length === 0 ? `<div class="empty-note">no events</div>` : ""}
      ${data.events.map((e) => `
        <div class="event-row">
          <span class="event-time">${new Date(e.ts * 1000).toLocaleString([], {
            month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>
          <span class="event-badge ${e.severity === "danger" ? "danger" : e.severity === "warning" ? "warning" : "info"}">
            ${esc(e.type.replaceAll("_", " "))}</span>
          <span class="event-msg">${esc(e.message)}</span>
        </div>`).join("")}
    </div>
  </div>`;

  $$("[data-filter]", el).forEach((p) => {
    p.onclick = () => { filter = p.dataset.filter; render(el); };
  });
}
