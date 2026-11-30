// NAS100 headline bias bar (top of every page): today's market-moving headlines scored
// bearish / bullish for the Nasdaq, checked against NAS100's actual move today.
// Only today's headlines count, so it clears itself at your local midnight.
import { $, esc, isSnoozed } from "./util.js";
import { api } from "./api.js";
import * as sound from "./alertsound.js";

let open = false;
let last = null;
const ls = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };

function midnight() { const d = new Date(); d.setHours(0, 0, 0, 0); return Math.floor(d.getTime() / 1000); }
const hm = (ts) => new Date(ts * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: true,
  timeZone: "America/New_York" });

function render() {
  const el = $("#biasbar");
  if (!el) return;
  const b = last;
  if (!b || b.lean === "neutral" || b.strength === "none" || b.strength === "weak"
      || isSnoozed("all") || isSnoozed(`bias:NAS100:${b.lean}`)) { el.className = "biasbar hidden"; return; }
  el.dataset.snz = `bias:NAS100:${b.lean}`;           // right-click -> dismiss menu
  const bear = b.lean === "bearish";
  const themes = b.themes.filter(([n]) => (bear ? !n.startsWith("+") : n.startsWith("+")))
    .slice(0, 3).map(([n, c]) => `${esc(n.replace(/^\+/, ""))} <span class="bb-n">${c}</span>`).join(" · ");
  const p = b.price;
  const pct = p && p.day_pct != null ? `${p.day_pct > 0 ? "+" : ""}${p.day_pct.toFixed(2)}%` : null;
  const check = !pct ? "" : b.price_check === "confirms"
    ? `<span class="bb-ok">✓ price confirms: NAS100 ${pct} since midnight</span>`
    : b.price_check === "against" ? `<span class="bb-warn">⚠ price disagrees: NAS100 ${pct} since midnight</span>`
      : `<span class="mut">NAS100 ${pct} since midnight</span>`;
  el.className = `biasbar ${bear ? "bear" : "bull"} ${b.strength}`;
  el.innerHTML = `
    <button type="button" class="bb-head" data-bb-toggle="1" aria-expanded="${open}">
      <span class="bb-icon">${bear ? "📉" : "📈"}</span>
      <span class="bb-main"><b>NAS100 news bias: ${bear ? "BEARISH ▼" : "BULLISH ▲"}</b>
        <span class="bb-str">${esc(b.strength)}</span>
        <span class="bb-sub">${b.count} headlines today · ${themes}</span></span>
      <span class="bb-check">${check}</span>
      <span class="bb-caret">${open ? "▴" : "▾"}</span>
    </button>
    ${open ? `<div class="bb-body">
      <div class="bb-note">${bear
        ? "Headline flow favours <b>shorts</b> on NAS100 today."
        : "Headline flow favours <b>longs</b> on NAS100 today."}
        ${b.price_check === "confirms" ? " Price is moving the same way." : b.price_check === "against" ? " <b>But price is moving the other way</b> — be careful." : ""}
        This is a bias, not an entry: much of the move can already be priced in by the time headlines are out,
        so take a short only on your own setup, with a stop.</div>
      <ul class="bb-list">${b.headlines.map((h) => `<li class="${h.dir}">
        <span class="bb-t">${hm(h.ts)}</span>
        <span class="bb-d">${h.dir === "bear" ? "▼" : h.dir === "bull" ? "▲" : "•"}</span>
        <span class="bb-h">${h.link ? `<a href="${esc(h.link)}" target="_blank" rel="noopener noreferrer">${esc(h.title)}</a>` : esc(h.title)}
          <span class="mut"> · ${esc(h.source)} · ${esc(h.themes.join(", "))}</span></span></li>`).join("")}</ul>
    </div>` : ""}`;
}

async function poll() {
  try {
    last = await api.newsBias(midnight());
  } catch { return; }
  render();
  // one beep the first time today the bias turns strong (respects Mute)
  if (last && last.strength === "strong" && last.lean !== "neutral") {
    const key = `${new Date().toDateString()}|${last.lean}`;
    if (ls("vd.bias.alerted") !== key) { lsSet("vd.bias.alerted", key); if (!sound.isMuted()) sound.play("news"); }
  }
}

export function initBiasBar() {
  const el = $("#biasbar");
  if (!el) return;
  window.addEventListener("vd:snoozed", () => { el.classList.remove("snz-hidden"); render(); });
  el.addEventListener("click", (e) => {
    if (e.target.closest("a")) return;
    if (e.target.closest("[data-bb-toggle]")) { open = !open; render(); }
  });
  poll();
  setInterval(poll, 60000);
}
