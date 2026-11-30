// Always-on strip under the header: day-change % ticker, news highlight and sound.
import { $, esc, fmtDur, snoozeKey, isSnoozed, toast, goldChip } from "./util.js";
import { api } from "./api.js";
import * as snd from "./alertsound.js";

// ---- Chg% ticker --------------------------------------------------------
const fmtPx = (v) => (v == null ? "—" : v >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 1 })
  : v.toFixed(2));

async function loadTicker() {
  const el = $("#ticker");
  if (!el) return;
  try {
    const { rows } = await api.ticker();
    const pc = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
    const tx = (v) => (v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%");
    el.innerHTML = rows.map((r) => `
      <div class="tk-item" title="${esc(r.symbol || "no data")} · vs previous daily / weekly / monthly close">
        <div class="tk-top">
          <span class="tk-name">${esc(r.label)}</span>
          <span class="tk-px">${fmtPx(r.price)}</span>
          <span class="tk-chg ${pc(r.chg_pct)}">${tx(r.chg_pct)}</span></div>
        <div class="tk-sub">
          <span>W <b class="${pc(r.wk_pct)}">${tx(r.wk_pct)}</b></span>
          <span>M <b class="${pc(r.mo_pct)}">${tx(r.mo_pct)}</b></span></div></div>`).join("");
  } catch { /* desk busy; keep last values */ }
}

// ---- news strip ---------------------------------------------------------
function newsState(live) {
  const n = live?.news;
  if (!n) return null;
  const now = Date.now() / 1000;
  const b = n.blackout;
  if (b?.active) {
    return { level: "live", key: "blackout",
      html: `<b>NEWS NOW</b> · ${esc(b.event)} ${b.phase === "before" ? `in ${fmtDur(b.in_sec)}` : "just released"}`
        + ` · trading blackout, ${fmtDur(b.until_sec)} left. Spreads and slippage are wild.` };
  }
  // anything released in the last 30 minutes, with its actual
  const rec = (n.recent || []).filter((e) => e.ts && now - e.ts < 1800 && now >= e.ts);
  if (rec.length) {
    const e = rec[0];
    return { level: "recent", key: "recent:" + e.key,
      html: `<b>JUST RELEASED</b> · ${esc(e.title)}`
        + (e.actual != null ? ` · actual <b>${esc(e.actual)}</b>` : "")
        + (e.forecast ? ` · forecast ${esc(e.forecast)}` : "")
        + (e.previous ? ` · prev ${esc(e.previous)}` : "") };
  }
  const nx = n.next;
  if (nx && nx.in_sec > 0) {
    const lvl = nx.in_sec <= 900 ? "live" : nx.in_sec <= 3600 ? "soon" : "later";
    const when = new Date(nx.ts * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
    return { level: lvl, key: "next:" + nx.key,
      html: `<b>${nx.in_sec > 12 * 3600 ? "NEXT NEWS" : "NEWS"} IN ${fmtDur(nx.in_sec)}</b> · ${esc(nx.title)} (${esc(nx.currency)} ${esc(nx.impact)})`
        + ` · ${esc(when)}`
        + (nx.forecast ? ` · forecast ${esc(nx.forecast)}` : "")
        + (nx.previous ? ` · prev ${esc(nx.previous)}` : "") };
  }
  return { level: "later", key: "none", html: "<b>NEWS</b> · nothing scheduled right now" };
}

// "live" news (blackout, or news within 15 min) flashes for 5 s when it starts, then stays red
let liveKey = null, liveAt = 0;
function renderNews(live) {
  const el = $("#newsbar");
  if (!el) return;
  const s = newsState(live);
  if (!s) { el.className = "newsbar hidden"; el.innerHTML = ""; liveKey = null; return; }
  if (s.level === "live") { if (liveKey !== s.key) { liveKey = s.key; liveAt = Date.now(); } } else liveKey = null;
  const flash = s.level === "live" && Date.now() - liveAt < 5000 ? " flash" : "";
  el.className = `newsbar ${s.level}${flash}`;
  el.innerHTML = `<span class="nb-ico">📰</span><span class="nb-text">${s.html}</span>`;
}

// ---- latest news results (top bar) ---------------------------------------
function renderNewsRes(live) {
  const el = $("#newsres");
  if (!el) return;
  const now = Date.now() / 1000;
  // only results released TODAY (your local calendar day); yesterday's prints drop off at midnight
  const today = new Date().toDateString();
  const rec = (live?.news?.recent || []).filter((e) => e.ts && e.ts <= now && e.actual != null && e.actual !== ""
    && new Date(e.ts * 1000).toDateString() === today)
    .slice(0, 3);
  if (!rec.length) { el.innerHTML = ""; return; }          // nothing released today: no card at all
  const arrow = { up: "▲", down: "▼" };
  el.innerHTML = rec.map((e) => {
    const r = e.reaction || {};
    const cls = r.beat === true ? "pos" : r.beat === false ? "neg" : "";
    const ago = fmtDur(now - e.ts);
    const meant = r.usd || r.gold
      ? `<span class="nr-meant">USD ${arrow[r.usd] || "="} · Gold ${arrow[r.gold] || "="}</span>` : "";
    return `<div class="nr-item" title="${esc(r.note || e.title)}">
      <div class="nr-top"><span class="nr-name">${esc(e.title)}</span><span class="nr-ago">${esc(ago)} ago</span></div>
      <div class="nr-sub"><b class="${cls}">${esc(e.actual)}</b>
        <span>fc ${esc(e.forecast || "—")}</span><span>prev ${esc(e.previous || "—")}</span>${meant}</div></div>`;
  }).join("");
}

// ---- DXY / Oil / Gold strip -----------------------------------------------
function renderIM(live) {
  const el = $("#imstrip");
  if (!el) return;
  const im = live?.intermarket;
  const d = im?.rows?.DXY, o = im?.rows?.OIL, g = im?.rows?.GOLD;
  if (!im?.enabled || !d || !g) { el.className = "imstrip hidden"; el.innerHTML = ""; return; }
  const tx = (v) => (v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%");
  const cl = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
  const cc = (c) => (c == null ? "—" : (c > 0 ? "+" : "") + c.toFixed(2));
  // green = the pair is behaving the way it normally does (working together), red = it isn't
  const hot = (c) => (c == null ? "" : c <= -0.2 ? "ok" : "bad");
  const opened = d.open_ago != null && d.open_ago <= 7200 && d.since_open != null
    ? ` · since open <b class="${cl(d.since_open)}">${tx(d.since_open)}</b>` : "";
  const alerts = im.alerts || [];
  el.className = "imstrip";            // no flashing; the banners carry the alerts
  el.innerHTML = `
    <span class="im-k">DXY 15m <b class="${cl(d.chg15)}">${tx(d.chg15)}</b>${opened}${d.stale ? " (closed)" : ""}</span>
    ${o ? `<span class="im-k">Oil 15m <b class="${cl(o.chg15)}">${tx(o.chg15)}</b>${o.stale ? " (closed)" : ""}</span>` : ""}
    <span class="im-k">Gold 15m <b class="${cl(g.chg15)}">${tx(g.chg15)}</b></span>
    ${im.rows?.NAS ? `<span class="im-k">NAS100 5m <b class="${cl(im.rows.NAS.chg5)}">${tx(im.rows.NAS.chg5)}</b> · 15m <b class="${cl(im.rows.NAS.chg15)}">${tx(im.rows.NAS.chg15)}</b></span>` : ""}
    ${im.pairs?.NAS_DXY != null ? `<span class="im-c ${im.pairs.NAS_DXY >= 0.2 ? "ok" : "bad"}" title="Positive = Nasdaq and the dollar are moving together right now.">NAS↔DXY <b>${cc(im.pairs.NAS_DXY)}</b></span>` : ""}
    <span class="im-c ${hot(im.pairs?.DXY)}" title="1-minute return correlation over the last 60 bars. Negative = they move opposite.">DXY↔Gold <b>${cc(im.pairs?.DXY)}</b></span>
    ${o ? `<span class="im-c ${hot(im.pairs?.OIL)}" title="Negative = they move opposite.">Oil↔Gold <b>${cc(im.pairs?.OIL)}</b></span>` : ""}`;
}

// ---- sound --------------------------------------------------------------
// What is active right now -> how loudly and how often to repeat it.
function activeAlerts(live) {
  const m = new Map();
  if (!live?.connected) return m;
  const OVER = new Set(["rapid_fire", "rapid_fire_caution", "overtrading", "near_overtrading"]);
  const allOff = isSnoozed("all");                    // "Dismiss ALL alerts" from the right-click menu
  for (const w of live.warnings || []) {
    if (allOff || isSnoozed(snoozeKey(w))) continue;  // paused from its banner
    if (w.code && w.code.startsWith("geo_")) {        // news alerts: speak once, repeat only after 30 min
      m.set("w:" + w.code, { kind: w.level === "danger" ? "danger" : "caution", every: 30 * 60000, say: w.say || "News alert" });
      continue;
    }
    const over = OVER.has(w.code);
    if (w.level === "danger") {
      m.set("w:" + w.code + w.message.slice(0, 18),
        { kind: "danger", every: 25000, say: over ? "Danger. Overtrading. Stop trading." : "Danger" });
    } else if (w.level === "warning") {
      m.set("w:" + w.code, { kind: "caution", every: w.code.startsWith("im_") ? 120000 : 90000,
        say: w.say || (over ? "Caution. Overtrading." : "Caution") });
    }
  }
  const ac = live.autoclose || {};
  if (ac.max_trades_enforcing) m.set("cap", { kind: "danger", every: 25000, say: "Danger. Trade limit hit." });
  if (ac.daily_loss_enforcing || ac.bots_flattening) m.set("dl", { kind: "danger", every: 25000, say: "Danger. Daily loss limit hit." });
  if (live.killswitch?.active) m.set("kill", { kind: "danger", every: 40000, say: "Kill switch active." });
  for (const rr of (live.locked?.reasons || []).filter((x) => !allOff && !isSnoozed(snoozeKey({ message: x })))) m.set("lock:" + rr.slice(0, 20), { kind: "caution", every: 120000, say: "Caution" });

  const n = live.news;
  if (n?.blackout?.active) m.set("blackout", { kind: "danger", every: 60000, say: "News blackout." });
  const nx = n?.next;
  if (nx && nx.in_sec > 0) {
    if (nx.in_sec <= 300) m.set("news5:" + nx.key, { kind: "danger", say: "News in five minutes." });
    else if (nx.in_sec <= 900) m.set("news15:" + nx.key, { kind: "news", say: "News soon." });
  }
  return m;
}

// New rule-breach events (oversized lot, trade after goal, ...) that are not in `warnings`.
const QUIET = new Set(["copy_toggle", "copy_dry_open", "copy_dry_close", "copy_open", "copy_close",
  "copy_partial", "copy_stops", "tunnel_up", "tunnel_discord_sent", "remote_login", "startup",
  "audit_action", "copy_skipped", "copy_warn", "intermarket", "news_alert"]);   // news_alert: own beep below

// Hot-headline alerts (FinancialJuice squawk, fast moves, big prints) show on EVERY page and desk
// in the "Breaking" strip at the top, which keeps the last hour's headlines on screen until you
// clear them (news goes to the desk, not Discord). Only headlines that arrive while the page is
// open beep and pop up; opening a page shows recent ones silently. The desk-wide mute still wins
// for the beep (snd.play is silent while muted); the strip shows either way.
const BREAK_WINDOW = 3600;                  // keep a headline on screen for an hour
const BREAK_MAX = 5;
let lastAlert = null;
let breakItems = [];
let breakCleared = 0;                       // every headline up to this seq was cleared
let breakHidden = new Set();                // single headlines dismissed with ×
try {
  breakCleared = Number(localStorage.getItem("vd.breakCleared")) || 0;
  breakHidden = new Set(JSON.parse(localStorage.getItem("vd.breakHidden") || "[]"));
} catch { /* private window: nothing remembered */ }

const hhmm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function agoText(sec) {
  if (sec < 60) return "just now";
  if (sec < 3600) return `${Math.floor(sec / 60)} min ago`;
  return `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m ago`;
}

function renderBreaking(flash) {
  const el = $("#breaking");
  if (!el) return;
  const now = Date.now() / 1000;
  const rows = breakItems.filter((a) => a.seq > breakCleared && !breakHidden.has(a.seq) && now - a.ts < BREAK_WINDOW)
    .sort((a, b) => b.ts - a.ts).slice(0, BREAK_MAX);          // newest headline on top, by its own time
  if (!rows.length) { el.className = "breaking hidden"; el.innerHTML = ""; return; }
  el.className = "breaking" + (flash ? " flash" : el.classList.contains("flash") ? " flash" : "");
  el.innerHTML = `<div class="bk-head"><b>🔴 BREAKING</b><span class="bk-sub">market-moving headlines · last hour</span>`
    + `<button class="bk-clear" type="button" data-bk="all">Clear all</button></div>`
    + rows.map((a) => `<div class="bk-row${now - a.ts < 300 ? " new" : ""}">`
      + `<span class="bk-time">${hhmm(a.ts)}</span><span class="bk-title">${esc(a.title)}${goldChip(a)}</span>`
      + `<span class="bk-meta">${esc(a.source)} · ${agoText(now - a.ts)}</span>`
      + `<button class="bk-x" type="button" data-bk="${a.seq}" title="Dismiss this headline" aria-label="Dismiss">×</button></div>`)
      .join("");
}

function initBreaking() {
  const el = $("#breaking");
  if (!el) return;
  el.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-bk]");
    if (!b) return;
    if (b.dataset.bk === "all") {
      breakCleared = Math.max(breakCleared, ...breakItems.map((a) => a.seq), 0);
      breakHidden = new Set();
    } else breakHidden.add(Number(b.dataset.bk));
    try {
      localStorage.setItem("vd.breakCleared", String(breakCleared));
      localStorage.setItem("vd.breakHidden", JSON.stringify([...breakHidden].filter((s) => s > breakCleared).slice(-50)));
    } catch { /* not remembered */ }
    el.classList.remove("flash");
    renderBreaking(false);
  });
  el.addEventListener("animationend", () => el.classList.remove("flash"));
}

async function pollNewsAlerts() {
  try {
    const q = lastAlert === null ? "" : `?after=${lastAlert}`;
    const r = await fetch(`/api/hotnews/alerts${q}`, { cache: "no-store" }).then((x) => x.json());
    const seq = r.seq || 0;
    if (lastAlert !== null && seq < lastAlert) {          // the shared list was reset: start over
      lastAlert = null; breakItems = []; breakCleared = 0; breakHidden = new Set();
      return pollNewsAlerts();
    }
    const items = r.items || [];
    const fresh = lastAlert === null ? [] : items.filter((a) => a.seq > lastAlert);
    lastAlert = Math.max(lastAlert ?? 0, seq);
    const known = new Set(breakItems.map((a) => a.seq));
    for (const a of items) if (!known.has(a.seq)) breakItems.push(a);
    breakItems = breakItems.sort((a, b) => a.seq - b.seq).slice(-50);
    renderBreaking(fresh.length > 0);
    if (!fresh.length) return;
    snd.play("news");
    const gold = { up: " · GOLD ▲", down: " · GOLD ▼", mixed: " · GOLD ⇅" };
    for (const a of fresh.slice(-3)) toast(`🔴 ${a.title} — ${a.source}${gold[a.gold] || ""}`, "err");
  } catch { /* offline: try again next time */ }
}
let lastEvent = null;
async function pollEvents() {
  try {
    const { events } = await api.events("?limit=10");
    if (!events?.length) return;
    const top = Math.max(...events.map((e) => e.id));
    if (lastEvent === null) { lastEvent = top; return; }
    const fresh = events.filter((e) => e.id > lastEvent && !QUIET.has(e.type));
    lastEvent = Math.max(lastEvent, top);
    if (fresh.some((e) => e.severity === "danger")) snd.play("danger");
    else if (fresh.some((e) => e.severity === "warning")) snd.play("caution");
  } catch { /* ignore */ }
}

function paintSoundBtn() {
  const b = $("#snd-btn");
  if (!b) return;
  if (snd.isMuted()) { b.textContent = "🔇 Muted"; b.className = "snd-btn off"; }
  else if (!snd.isReady()) { b.textContent = "🔈 Sound ON · tap anywhere once"; b.className = "snd-btn need"; }
  else { b.textContent = "🔊 Sound on"; b.className = "snd-btn on"; }
}

// Mute is kept on the desk (not just in this browser) so a new public link, another
// device or a cleared browser does not silently turn the sound back on.
// ONE mute for every desk, tab and device: it is stored in a file all four desks share, so
// muting Main also mutes BlueGuardian, Vantage #2, Live, and the phone.
function setMute(v) {
  snd.setMuted(v);
  fetch("/api/ui/shared", { method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mute: !!v }) }).catch(() => {});
}
async function loadMute() {
  try {
    const s = await fetch("/api/ui/shared").then((r) => r.json());
    if (typeof s?.mute === "boolean" && s.mute !== snd.isMuted()) { snd.setMuted(s.mute); paintSoundBtn(); }
  } catch { /* offline: keep the local value */ }
}

// One click hides/shows the news bar, market strip and alert banners together. Sound and
// voice alerts keep working while it is hidden; the label shows how many banners are tucked away.
function initAlertToggle() {
  const btn = document.getElementById("alert-toggle"), zone = document.getElementById("alertzone");
  if (!btn || !zone) return;
  let hidden = false;
  try { hidden = localStorage.getItem("vd.alerts") === "hidden"; } catch {}
  const paint = () => {
    zone.classList.toggle("collapsed", hidden);
    btn.classList.toggle("collapsed", hidden);
    const n = document.querySelectorAll("#banners .banner, #banners > *").length;
    const hot = document.getElementById("newsbar") && !document.getElementById("newsbar").classList.contains("hidden");
    document.getElementById("alert-toggle-label").textContent =
      hidden ? `Alerts hidden${n ? ` · ${n} active` : ""}${hot ? " · news" : ""} — click to show` : "Alerts — click to hide";
  };
  btn.onclick = () => {
    hidden = !hidden;
    try { localStorage.setItem("vd.alerts", hidden ? "hidden" : "shown"); } catch {}
    paint();
  };
  const b = document.getElementById("banners");
  if (b) new MutationObserver(paint).observe(b, { childList: true });
  paint();
}

export function initWatchbar() {
  let unlockedByThisTap = false;
  const unlockOnce = () => {
    if (!snd.isReady()) {
      unlockedByThisTap = true;                       // stays true for the whole tap's event burst
      setTimeout(() => { unlockedByThisTap = false; }, 600);
    }
    snd.unlock();
    paintSoundBtn();
  };
  // Sound is on by default. Browsers only start audio after a touch or key press, so any of
  // these on the page switches it on, and a page that was allowed to autoplay starts at once.
  for (const ev of ["pointerdown", "touchstart", "touchend", "click", "keydown"]) {
    document.addEventListener(ev, unlockOnce, { passive: true });
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) snd.unlock(); });
  snd.unlock();
  const b = $("#snd-btn");
  if (b) b.onclick = () => {
    snd.unlock();
    // the tap that first unlocks audio must not also mute it
    // Mute always wins: only a muted button is turned back on, and only the very first tap
    // of the page (which merely unlocks audio) is kept from muting.
    if (snd.isMuted()) { setMute(false); setTimeout(() => snd.play("caution"), 60); }
    else if (!unlockedByThisTap) setMute(true);
    unlockedByThisTap = false;
    paintSoundBtn();
  };
  initAlertToggle();
  loadMute();
  setInterval(loadMute, 5000);                         // another tab / device muting reaches here within 5 s
  paintSoundBtn();
  setInterval(paintSoundBtn, 2000);
  loadTicker();
  setInterval(loadTicker, 3000);
  setInterval(pollEvents, 4000);
  initBreaking();
  pollNewsAlerts();
  setInterval(pollNewsAlerts, 10000);
}

// Entry / exit sounds. The first payload is only a baseline, so opening the page
// never replays old trades.
let seenPos = null;
let seenClose = null;
function tradeSounds(live) {
  if (!live?.connected) return;
  const pos = new Set((live.positions || []).map((p) => p.ticket));
  const closes = live.closes_recent || [];
  if (seenPos === null || seenClose === null) {
    seenPos = pos;
    seenClose = new Set(closes.map((c) => c.ticket));
    return;
  }
  const fresh = closes.filter((c) => !seenClose.has(c.ticket));
  const opened = [...pos].some((t) => !seenPos.has(t));
  seenPos = pos;
  for (const c of closes) seenClose.add(c.ticket);
  let closedSay = "";
  if (fresh.length) {
    const c = fresh[0];
    const cm = String(c.comment || "").toLowerCase();
    if (c.reason === 5 || cm.includes("[tp")) { snd.play("tp"); closedSay = "TP done"; }
    else if (c.reason === 4 || cm.includes("[sl")) { snd.play("sl"); closedSay = "SL hit"; }
    else { snd.play(c.pnl >= 0 ? "win" : "loss"); closedSay = "Order closed"; }
  }
  if (opened && !fresh.length) snd.play("enter");
  const say = [closedSay, opened && "Order placed"].filter(Boolean).join(". ");
  if (say) setTimeout(() => snd.speak(say), fresh.length ? 900 : 350);       // after the beep
}

export function updateWatchbar(live) {
  tradeSounds(live);
  renderNews(live);
  renderNewsRes(live);
  renderIM(live);
  snd.sync(activeAlerts(live));
}
