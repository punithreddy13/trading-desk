export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// Amounts are in the ACCOUNT's currency. Exness cent accounts report USC (US cents),
// so 30054.54 there is $300.54: label it ¢, never $.
const CUR_SYM = { USD: "$", USC: "¢", EUR: "€", GBP: "£", JPY: "¥", AUD: "A$", CAD: "C$" };
let curSym = "$";
let curCode = "USD";
// Cent accounts (USC): the header's "$" switch shows every amount in dollars (cents / 100).
// Only how numbers are SHOWN changes; anything typed in or sent to the desk stays in cents.
let usdView = (() => { try { return localStorage.getItem("vd.usdView") === "1"; } catch { return false; } })();
export const isCentAccount = () => curCode === "USC";
export const usdOn = () => usdView && isCentAccount();
export function setUsdView(on) {
  usdView = !!on;
  try { localStorage.setItem("vd.usdView", usdView ? "1" : "0"); } catch { /* private mode */ }
}
const k = () => (usdOn() ? 0.01 : 1);
const sym = () => (usdOn() ? "$" : curSym);
export function setCurrency(code) { curCode = code || "USD"; curSym = CUR_SYM[code] || (code ? code + " " : "$"); }
// For chart price axes: a raw account-currency value as shown text (cent accounts in $ view)
export const viewAmount = (v) => (v == null ? v : v * k());

export function money(v, { sign = false, dash = false } = {}) {
  if (v === null || v === undefined || Number.isNaN(v)) return dash ? "—" : `${sym()}0.00`;
  const x = v * k();
  const s = sign && x > 0.004 ? "+" : x < -0.004 ? "-" : "";
  return `${s}${sym()}${Math.abs(x).toFixed(2)}`;
}

export function pnlClass(v) {
  if (v === null || v === undefined || Math.abs(v) < 0.005) return "mut";
  return v > 0 ? "pos" : "neg";
}

export function num(v, d = 2) {
  return v === null || v === undefined ? "—" : Number(v).toFixed(d);
}

export function pct(v) {
  if (v === null || v === undefined) return "—";
  return `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
}

export function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleString([], {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function fmtDate(iso) {
  return new Date(iso + "T00:00:00").toLocaleDateString([], {
    weekday: "short", month: "short", day: "numeric",
  });
}

export function esc(s) {
  const d = document.createElement("div");
  d.textContent = String(s ?? "");
  return d.innerHTML;
}

// What a headline means for gold (backend/goldbias.py rule of thumb), shown right beside it:
// a GOLD ▲ / ▼ / ⇅ chip plus the reason in a few words. Empty when the headline has no gold read.
const GOLD_LBL = { up: "GOLD ▲", down: "GOLD ▼", mixed: "GOLD ⇅" };
export function goldChip(i) {
  if (!GOLD_LBL[i?.gold]) return "";
  const why = esc(i.gold_why || "").replace(/"/g, "&quot;");
  return ` <span class="gold-chip ${i.gold}" title="What this usually means for gold: ${why}">${GOLD_LBL[i.gold]}</span>`
    + (i.gold_why ? `<span class="gold-why">${why}</span>` : "");
}

export function toast(msg, kind = "") {
  const holder = $("#toasts");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  holder.appendChild(el);
  setTimeout(() => el.remove(), 5000);
}

export function sourceOf(magic) {
  if (magic === 566001) return { label: "dashboard", cls: "dash" };
  if (magic === 568001) return { label: "po3-bot", cls: "bot" };
  if (magic === 569001) return { label: "ema-bot", cls: "bot" };
  if (magic === 563001) return { label: "vp-algo", cls: "bot" };
  if (magic === 0) return { label: "manual", cls: "" };
  return { label: `bot ${magic}`, cls: "bot" };
}

// How a trade ended, from MT5's deal reason (4 SL, 5 TP, 6 stop-out, 3 expert/bot,
// 0-2 you by hand) with the broker's "[sl ..]" / "[tp ..]" comment as a fallback.
export function closedBy(c) {
  const cm = String(c.comment || "").toLowerCase();
  if (c.reason === 5 || cm.includes("[tp")) return { label: "TP hit", cls: "win", tip: "Take-profit was hit" };
  if (c.reason === 4 || cm.includes("[sl")) return { label: "SL hit", cls: "loss", tip: "Stop-loss was hit" };
  if (c.reason === 6) return { label: "Stop-out", cls: "loss", tip: "Broker stop-out (margin)" };
  // The desk stamps its own close orders, so the comment says which rule or button did it.
  const tagged = [
    ["copy-close", "Copy follows source", "Closed because the source account closed the trade you copied"],
    ["profit-target", "Profit target", "The profit-target rule closed everything"],
    ["killswitch", "Kill switch", "The kill switch flattened the account"],
    ["daily-loss", "Daily-loss rule", "The daily-loss limit closed it"],
    ["max-trades", "Max-trades rule", "The max-trades limit closed it"],
    ["auto-close", "Auto-close rule", "An auto-close rule closed it"],
    ["auto-manage", "Auto-manage", "Auto-manage (target / trail / cash-out) closed it"],
    ["partial", "Scale-out button", "A dashboard scale-out button (50% / 30% …) closed part of it"],
    ["risk-dash close", "Dashboard close", "Closed by the dashboard: the Close button, or an older profit-target / rule close that was not labelled"],
  ];
  for (const [key, label, tip] of tagged) {
    if (cm.includes(key)) return { label, cls: "dash", tip };
  }
  if (c.reason === 3) return { label: "Bot / dashboard", cls: "bot", tip: "Closed by code: a bot or the dashboard (profit target, auto-manage, kill switch)" };
  if (c.reason === 0 || c.reason === 1 || c.reason === 2) return { label: "You (MT5)", cls: "", tip: c.reason === 1 ? "Closed from the MT5 phone app" : c.reason === 2 ? "Closed from MT5 web" : "Closed by hand inside the MT5 desktop terminal, not from this dashboard" };
  return { label: "—", cls: "", tip: "Close reason not recorded for this older trade" };
}

// "2h 14m" / "14m 03s" / "48s" — countdowns to a breach reset or a release
export function fmtDur(sec) {
  if (sec === null || sec === undefined) return "—";
  const s = Math.max(0, Math.round(sec));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m) return `${m}m ${String(ss).padStart(2, "0")}s`;
  return `${ss}s`;
}

export function moneyK(v) {
  if (v === null || v === undefined) return "—";
  const x = v * k(), a = Math.abs(x);
  if (a >= 1000) return `${sym()}${(x / 1000).toFixed(a >= 100000 ? 0 : 1)}K`;
  return `${sym()}${x.toFixed(0)}`;
}

// ---- 15-minute snooze for alert banners (and their sound/voice) ----------------
// Keyed by the alert's code, or by its text with the numbers stripped so a ticking
// value ("9 trades", "-0.11%") stays the same alert.
export const SNOOZE_MS = 15 * 60 * 1000;
export function snoozeKey(b) {
  return b.code ? "c:" + b.code : "m:" + String(b.message || "").replace(/[-+]?\d[\d.,:%$]*/g, "#").slice(0, 60);
}
function snoozeMap() {
  try { return JSON.parse(localStorage.getItem("vd.snooze") || "{}"); } catch { return {}; }
}
export function isSnoozed(key) {
  const until = snoozeMap()[key];
  return !!until && until > Date.now();
}
export function snooze(key, ms = SNOOZE_MS) {
  const m = snoozeMap(), now = Date.now();
  for (const k of Object.keys(m)) if (m[k] <= now) delete m[k];
  m[key] = now + ms;
  try { localStorage.setItem("vd.snooze", JSON.stringify(m)); } catch { /* private mode */ }
}

// ---- timezones (Hot News / Economic Calendar) ------------------------------
export const TZ_LIST = ["America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
  "America/Toronto", "America/Sao_Paulo", "Europe/London", "Europe/Berlin", "Europe/Paris", "Europe/Zurich",
  "Europe/Moscow", "Africa/Johannesburg", "Asia/Dubai", "Asia/Kolkata", "Asia/Singapore", "Asia/Hong_Kong",
  "Asia/Shanghai", "Asia/Tokyo", "Asia/Seoul", "Australia/Sydney", "Pacific/Auckland", "UTC"];
export const localTz = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };

const _fmtCache = new Map();
function _fmt(tz, opts) {
  const k = tz + JSON.stringify(opts);
  if (!_fmtCache.has(k)) _fmtCache.set(k, new Intl.DateTimeFormat("en-CA", { timeZone: tz, hourCycle: "h23", ...opts }));
  return _fmtCache.get(k);
}
// YYYY-MM-DD of an epoch (seconds) in a timezone
export function tzDay(ts, tz) { return _fmt(tz, { year: "numeric", month: "2-digit", day: "2-digit" }).format(ts * 1000); }
const _fmt12 = new Map();
// 12-hour clock with AM/PM, e.g. "7:00:00 PM" (or "8:30 AM" without seconds)
export function tzTime(ts, tz, sec = true) {
  const k = tz + (sec ? "s" : "");
  if (!_fmt12.has(k)) _fmt12.set(k, new Intl.DateTimeFormat("en-US", { timeZone: tz, hour: "numeric", minute: "2-digit",
    ...(sec ? { second: "2-digit" } : {}), hour12: true }));
  return _fmt12.get(k).format(ts * 1000);
}
// Eastern Time (New York) is the default for the news and calendar pages
export const EST = "America/New_York";
// minutes east of UTC for a timezone at a moment
export function tzOffsetMin(tz, ts = Date.now() / 1000) {
  const p = Object.fromEntries(_fmt(tz, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
    minute: "2-digit", second: "2-digit" }).formatToParts(ts * 1000).map((x) => [x.type, x.value]));
  const asUtc = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second);
  return Math.round((asUtc - Math.floor(ts) * 1000) / 60000);
}
export function tzLabel(tz) {
  const m = tzOffsetMin(tz); const s = m >= 0 ? "+" : "-"; const a = Math.abs(m);
  return `GMT${s}${Math.floor(a / 60)}${a % 60 ? ":" + String(a % 60).padStart(2, "0") : ""}`;
}
// epoch seconds of 00:00 on a YYYY-MM-DD day in a timezone
export function tzMidnight(day, tz) {
  const [y, mo, d] = day.split("-").map(Number);
  let guess = Date.UTC(y, mo - 1, d) / 1000;
  for (let i = 0; i < 2; i++) guess = Date.UTC(y, mo - 1, d) / 1000 - tzOffsetMin(tz, guess) * 60;
  return guess;
}
export function addDays(day, n) {
  const [y, mo, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, mo - 1, d + n)).toISOString().slice(0, 10);
}
export function dayTitle(day) {
  const [y, mo, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, mo - 1, d)).toLocaleDateString("en-US", { weekday: "long", month: "long",
    day: "numeric", year: "numeric", timeZone: "UTC" });
}
export function tzSelect(cur) {
  const list = TZ_LIST.includes(cur) ? TZ_LIST : [cur, ...TZ_LIST];
  const me = localTz();
  return list.map((z) => `<option value="${esc(z)}" ${z === cur ? "selected" : ""}>${z === me ? "Your timezone — " : ""}${esc(z.replace(/_/g, " "))} (${tzLabel(z)})</option>`).join("");
}
