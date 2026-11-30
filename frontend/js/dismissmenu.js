// Right-click (or long-press on a phone) any alert -> dismiss menu:
// this alert or ALL alerts, for 15 min / 1 hour / the rest of today, or bring them back.
// Alerts are anything carrying data-snz (banners, the NAS100 bias bar, ...).
// iPhone Safari never sends "contextmenu" on a long press (it selects text instead), so the
// long press is timed here from the touch events; CSS turns text selection off on alerts on
// touch screens so the iOS Copy / Search bubble does not cover the menu.
import { $, toast, snooze } from "./util.js";

const MIN = 60 * 1000;
const untilMidnight = () => { const d = new Date(); d.setHours(24, 0, 0, 0); return d.getTime() - Date.now(); };
let menu = null;

function close() { if (menu) { menu.remove(); menu = null; } }

function apply(key, ms, label) {
  snooze(key, ms);
  if (key === "all") document.querySelectorAll("[data-snz]").forEach((n) => n.classList.add("snz-hidden"));
  else document.querySelectorAll(`[data-snz="${CSS.escape(key)}"]`).forEach((n) => n.classList.add("snz-hidden"));
  window.dispatchEvent(new CustomEvent("vd:snoozed", { detail: { key } }));
  toast(label);
}

function restore() {
  try { localStorage.removeItem("vd.snooze"); } catch { /* private mode */ }
  document.querySelectorAll(".snz-hidden").forEach((n) => n.classList.remove("snz-hidden"));
  window.dispatchEvent(new CustomEvent("vd:snoozed", { detail: { key: "*" } }));
  toast("All dismissed alerts are back");
}

function open(x, y, key) {
  close();
  menu = document.createElement("div");
  menu.className = "dm-menu";
  menu.innerHTML = `
    <div class="dm-h">This alert</div>
    <button data-k="one" data-ms="${15 * MIN}">Dismiss for 15 min</button>
    <button data-k="one" data-ms="${60 * MIN}">Dismiss for 1 hour</button>
    <button data-k="one" data-ms="today">Dismiss for the rest of today</button>
    <div class="dm-h">All alerts</div>
    <button data-k="all" data-ms="${15 * MIN}">Dismiss ALL alerts · 15 min</button>
    <button data-k="all" data-ms="${60 * MIN}">Dismiss ALL alerts · 1 hour</button>
    <button data-k="all" data-ms="today">Dismiss ALL alerts · rest of today</button>
    <div class="dm-sep"></div>
    <button data-k="restore">Show dismissed alerts again</button>`;
  document.body.appendChild(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, innerWidth - r.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, innerHeight - r.height - 8))}px`;
  menu.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.k === "restore") restore();
    else {
      const ms = b.dataset.ms === "today" ? untilMidnight() : Number(b.dataset.ms);
      const when = b.dataset.ms === "today" ? "until midnight" : ms >= 60 * MIN ? "for 1 hour" : "for 15 min";
      if (b.dataset.k === "all") apply("all", ms, `All alerts dismissed ${when}`);
      else apply(key, ms, `Alert dismissed ${when}`);
    }
    close();
  });
}

const HOLD_MS = 500;      // how long a finger must rest on an alert
const MOVE_PX = 10;       // moving further than this is a scroll, not a long press
let openedAt = 0;         // when a long press opened the menu (the finger lift must not close it)

function initLongPress() {
  let timer = 0, sx = 0, sy = 0, fired = false;
  const cancel = () => { clearTimeout(timer); timer = 0; };
  document.addEventListener("touchstart", (e) => {
    fired = false;
    if (e.touches.length !== 1) { cancel(); return; }
    const a = e.target.closest("[data-snz]");
    // buttons count (the bias bar's whole header is a tap-to-expand button): the lift after a
    // long press is cancelled below, so the button does not also toggle
    if (!a || e.target.closest("input, select, textarea, .dm-menu")) return;
    const t = e.touches[0];
    sx = t.clientX; sy = t.clientY;
    cancel();
    timer = setTimeout(() => {
      timer = 0; fired = true; openedAt = Date.now();
      window.getSelection?.()?.removeAllRanges();
      try { if (navigator.userActivation?.hasBeenActive !== false) navigator.vibrate?.(15); } catch { /* no buzz */ }
      open(sx, sy, a.dataset.snz);
    }, HOLD_MS);
  }, { passive: true });
  document.addEventListener("touchmove", (e) => {
    if (!timer) return;
    const t = e.touches[0];
    if (Math.hypot(t.clientX - sx, t.clientY - sy) > MOVE_PX) cancel();
  }, { passive: true });
  document.addEventListener("touchend", (e) => {
    cancel();
    if (fired) { e.preventDefault(); fired = false; }     // no tap / click from the finger that opened the menu
  }, { passive: false });
  document.addEventListener("touchcancel", cancel, { passive: true });
}

export function initDismissMenu() {
  document.addEventListener("contextmenu", (e) => {
    const a = e.target.closest("[data-snz]");
    if (!a) return;
    e.preventDefault();
    if (Date.now() - openedAt < 1000) return;              // Android: the long press already opened it
    open(e.clientX, e.clientY, a.dataset.snz);
  });
  initLongPress();
  document.addEventListener("click", (e) => {
    if (!menu || e.target?.closest?.(".dm-menu")) return;
    if (Date.now() - openedAt < 700) return;               // the click iOS sends when the finger lifts
    close();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  window.addEventListener("scroll", close, { passive: true });
}
