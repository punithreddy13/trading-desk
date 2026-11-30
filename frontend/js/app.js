import { $, $$, money, pnlClass, esc, fmtDur, toast, snooze, snoozeKey, isSnoozed, usdOn, setUsdView } from "./util.js";
import { connect, subscribe, state } from "./store.js";
import { api, acctId } from "./api.js";
import * as overview from "./views/overview.js";
import * as news from "./views/news.js";
import * as bonds from "./views/bonds.js";
import * as manage from "./views/manage.js";
import * as calculators from "./views/calculators.js";
import * as market from "./views/market.js";
import * as calendar from "./views/calendar.js";
import * as trades from "./views/trades.js";
import * as execute from "./views/execute.js";
import * as journal from "./views/journal.js";
import * as risk from "./views/risk.js";
import * as goals from "./views/goals.js";
import * as alerts from "./views/alerts.js";
import * as po3 from "./views/po3.js";
import * as ema from "./views/ema.js";
import * as report from "./views/report.js";
import * as copy from "./views/copy.js";
import * as hotnews from "./views/hotnews.js";
import * as imview from "./views/imview.js";
import * as econcal from "./views/econcal.js";
import { initWatchbar, updateWatchbar } from "./watchbar.js";
import { initBiasBar } from "./biasbar.js";
import { initDismissMenu } from "./dismissmenu.js";
import { initBackground } from "./bgfx.js";
import { openAddAccount, openRemoveAccount } from "./addaccount.js";

const VIEWS = {
  overview: { mod: overview, title: "Overview", live: true },
  news:     { mod: news, title: "High-Impact USD News", live: false },
  bonds:    { mod: bonds, title: "US Bonds & Treasury", live: false },
  hotnews:  { mod: hotnews, title: "Hot News", live: false },
  imview:   { mod: imview, title: "Intermarket", live: false },
  econcal:  { mod: econcal, title: "Economic Calendar", live: false },
  calendar: { mod: calendar, title: "Trading Calendar", live: false },
  trades:   { mod: trades, title: "Live Trades", live: true },
  manage:   { mod: manage, title: "Auto-Manage", live: true },
  calculators: { mod: calculators, title: "Calculators", live: false },
  market:   { mod: market, title: "Market Check", live: false },
  execute:  { mod: execute, title: "Trade Execution", live: false },
  journal:  { mod: journal, title: "Trade Journal", live: false },
  report:   { mod: report, title: "Daily Report", live: false },
  copy:     { mod: copy, title: "Copy Trade", live: false },
  risk:     { mod: risk, title: "Risk Rules", live: false },
  goals:    { mod: goals, title: "Goal Settings", live: false },
  po3:      { mod: po3, title: "PO3 Signal Bot", live: false },
  ema:      { mod: ema, title: "EMA 9/15 Bot", live: false },
  alerts:   { mod: alerts, title: "Alerts & Logs", live: false },
};

let current = "overview";

function show(name) {
  const prev = VIEWS[current];
  if (prev?.mod.teardown) prev.mod.teardown();
  current = name;
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === name));
  // phone: the sidebar is a scrolling bottom tab bar - bring the active tab into view
  if (matchMedia("(max-width: 860px)").matches) {
    const a = $("#nav a.active"), bar = $("#nav");
    if (a && bar) {
      bar.scrollLeft += a.getBoundingClientRect().left - bar.getBoundingClientRect().left
        - (bar.clientWidth - a.offsetWidth) / 2;
    }
  }
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.id !== `view-${name}`));
  $("#view-title").textContent = VIEWS[name].title;
  VIEWS[name].mod.render($(`#view-${name}`), state.live);
}

$$("#nav a[data-view]").forEach((a) => (a.onclick = () => show(a.dataset.view)));
// The Futures Desk (its own app on this PC, :8821) is reached through this desk at /futures/,
// so its link works through the web link and on the phone too (same sign-in). An install without
// it (TradingDeskKit-NoFutures) answers 404 there: hide the link. 503 = installed but stopped: keep it.
fetch("/futures/api/state", { cache: "no-store" })
  .then((r) => { if (r.status === 404) $("#nav-futures")?.remove(); })
  .catch(() => {});

// ¢ <-> $ on cent accounts (click Equity in the header): redraw the header and the open page
$("#topbar-stats")?.addEventListener("click", (e) => {
  if (!e.target.closest("[data-usd-toggle]")) return;
  setUsdView(!usdOn());
  renderChrome(state.live);
  show(current);
  toast(usdOn() ? "Showing amounts in US dollars (¢ ÷ 100)" : "Showing amounts in cents");
});

function renderChrome(live) {
  const conn = $("#conn");
  if (!live || !live.connected) {
    conn.className = "conn err";
    $("#conn-text").textContent = "MT5 disconnected";
    $("#acct-pill").innerHTML = "";
    $("#topbar-stats").innerHTML = "";
    $("#m-status").innerHTML = `<span class="ms-dot err"></span>offline`;
    return;
  }
  conn.className = "conn ok";
  $("#conn-text").textContent = state.wsOk ? "live · websocket" : "live · polling";

  const a = live.account;
  $("#m-status").innerHTML = `<span class="ms-dot ok"></span>` +
    `<span class="${a.is_demo ? "tag-demo" : "tag-real"}">${a.is_demo ? "DEMO" : "REAL"}</span>`;
  $("#acct-pill").innerHTML = `
    <span class="${a.is_demo ? "tag-demo" : "tag-real"}">${a.is_demo ? "DEMO" : "REAL"}</span>
    #${a.login}<br><span style="color:var(--faint)">${esc(a.server)}</span>`;

  // headroom to the two money rules is the number that matters most here, so it
  // sits in the topbar on every view


  // margin + the leverage the book is ACTUALLY running, next to equity
  const ex = live.exposure;
  const marginCell = ex ? `
    <div class="ts-item"><div class="ts-label">Margin used</div>
      <div class="ts-value ${ex.margin_used_pct > 50 ? "neg"
        : ex.margin_used_pct > 25 ? "warn" : ""}">${money(ex.margin_used)}</div>
      <div class="ts-sub">${money(ex.free_margin)} free</div></div>` : "";
  const levCell = ex ? `
    <div class="ts-item"><div class="ts-label">Leverage now</div>
      <div class="ts-value ${ex.effective_leverage >= 100 ? "neg"
        : ex.effective_leverage >= 30 ? "warn" : ""}">${
        ex.effective_leverage ? ex.effective_leverage + ":1" : "flat"}</div>
      <div class="ts-sub">${ex.broker_leverage ? "broker " + ex.broker_leverage + ":1" : ex.last_observed ? "last " + ex.last_observed.leverage + ":1 on " + ex.last_observed.symbol : "acct max 1:" + ex.account_leverage}</div></div>` : "";

  $("#topbar-stats").innerHTML = `
    ${a.currency === "USC" ? `
    <div class="ts-item ts-link ts-usd${usdOn() ? " on" : ""}" data-usd-toggle="1"
         title="${usdOn() ? "Showing US dollars. Click to go back to cents" : "Cent account. Click to show every amount in US dollars"}">
      <div class="ts-label">Equity · ${usdOn() ? "$ ⇄ ¢" : "¢ ⇄ $"}</div>
      <div class="ts-value">${money(a.equity)}</div></div>` : `
    <div class="ts-item"><div class="ts-label">Equity</div>
      <div class="ts-value">${money(a.equity)}</div></div>`}
    ${marginCell}
    ${levCell}
    ${live.candle ? `
    <div class="ts-item ts-candle ${live.candle.stale ? "" :
        live.candle.closes_in_sec <= 300 ? "soon" : ""}">
      <div class="ts-label">${live.candle.timeframe} close</div>
      <div class="ts-value js-candle" data-at="${live.candle.closes_at || 0}">${
        live.candle.stale ? "—" : fmtDur(live.candle.closes_in_sec)}</div>
      <div class="ts-sub">${live.candle.stale ? "market closed"
        : "broker UTC+" + live.candle.server_offset_h}</div></div>` : ""}
    <div class="ts-item ts-link" data-goto="trades" title="Open Live Trades"><div class="ts-label">Floating ›</div>
      <div class="ts-value ${pnlClass(a.floating_pnl)}">${money(a.floating_pnl, { sign: true })}</div></div>
    <div class="ts-item"><div class="ts-label">Today</div>
      <div class="ts-value ${pnlClass(live.pnl.daily_total)}">${money(live.pnl.daily_total, { sign: true })}</div></div>`;

  $("#nav-pos-count").textContent = live.positions?.length || "";


  const mg = live.manage;
  $("#nav-manage").textContent = mg?.enabled ? (mg.dry_run ? "DRY" : "ON") : "";
  $("#nav-manage").classList.toggle("danger", !!(mg?.enabled && !mg.dry_run));

  const nb = live.news?.blackout;
  const nnext = live.news?.next;
  $("#nav-news").textContent = nb?.active ? "LIVE"
    : nnext && nnext.in_sec < 6 * 3600 ? fmtDur(nnext.in_sec) : "";
  $("#nav-news").classList.toggle("danger", !!nb?.active);

  const banners = [];
  if (live.live_guard) banners.push({ level: "info", message: live.live_guard });

  if (mg?.enabled && !mg.dry_run) {
    banners.push({ level: "warning",
      message: "AUTO-MANAGE IS LIVE — this dashboard is closing positions and "
        + "moving stops on its own. Manual and dashboard trades only; bots are "
        + "untouched." });
  }
  for (const a of mg?.acted || []) {
    if (a.ok === false) {
      banners.push({ level: "danger",
        message: `Auto-manage could not act on ${a.symbol} #${a.ticket}: ${a.message}` });
    }
  }

  const k = live.killswitch;
  if (k?.active) {
    banners.push({ level: "danger",
      message: `KILL SWITCH ACTIVE — ${fmtDur(k.remaining_sec)} remaining`
        + (k.reason ? ` (${k.reason})` : "")
        + (k.enforcing && k.close_new
          ? ". Anything you open is being auto-closed." : ". No new trades.") });
  }

  // a heads-up before the blackout starts, so a position can be closed in time
  const nx = live.news?.next;
  if (!live.news?.blackout?.active && nx && nx.in_sec > 0 && nx.in_sec < 3600) {
    banners.push({ level: "warning",
      message: `${nx.title} in ${fmtDur(nx.in_sec)}. Flatten or widen stops before `
        + "the release — slippage through a stop is a daily-limit breach." });
  }
  if (live.locked?.locked) {
    for (const rr of live.locked.reasons) banners.push({ level: "danger", message: rr });
  }
  for (const w of live.warnings || []) {
    // the lock banner already covers the daily-loss warning
    if (live.locked?.locked && w.code === "daily_loss") continue;
    banners.push(w);
  }
  if (live.autoclose?.armed) {
    banners.push({ level: "info",
      message: "Auto-close armed: positions get flattened when floating loss breaches the per-trade max." });
  }
  if (live.autoclose?.max_trades_enforcing) {
    banners.push({ level: "danger",
      message: "TRADE CAP ENFORCED: daily trade limit hit — any new position you open is being auto-closed. Step away." });
  } else if (live.autoclose?.close_after_max_trades) {
    banners.push({ level: "info",
      message: "Trade-cap auto-close armed: new trades will be closed once you hit your daily trade limit." });
  }
  if (live.autoclose?.bots_flattening) {
    banners.push({ level: "danger",
      message: "CIRCUIT BREAKER: daily loss limit hit — flattening ALL positions including your bots. They may re-open; re-closed each tick." });
  }
  if (live.autoclose?.daily_loss_enforcing) {
    banners.push({ level: "danger",
      message: "DAILY LOSS STOP ENFORCED: net loss limit hit — any new position you open is being auto-closed. Step away." });
  } else if (live.autoclose?.close_new_after_daily_loss) {
    banners.push({ level: "info",
      message: "Daily-loss auto-close armed: new trades will be closed once you hit your net daily loss limit." });
  }
  // Click a banner to pause it (and its sound/voice) for 15 minutes.
  const bEl = $("#banners");
  if (!bEl.dataset.snzBound) {
    bEl.dataset.snzBound = "1";
    bEl.addEventListener("click", (e) => {
      const d = e.target.closest("[data-snz]");
      if (!d) return;
      snooze(d.dataset.snz);
      d.remove();
      toast("Alert paused for 15 min");
    });
  }
  const allOff = isSnoozed("all");
  const shown = banners.filter((b) => !allOff && !isSnoozed(snoozeKey(b)));
  // A new alert flashes for its first 5 seconds, then stays as a steady highlight. The banners are
  // redrawn on every payload, so the flash is keyed to when each alert was FIRST seen and resumed
  // with a negative delay -- a redraw never restarts it.
  const now = Date.now();
  const keep = new Set();
  bEl.innerHTML = shown.map((b) => {
    const k = snoozeKey(b);
    keep.add(k);
    if (!bannerSeen.has(k)) bannerSeen.set(k, now);
    const age = now - bannerSeen.get(k);
    const flash = age < FLASH_MS ? ` flash" style="animation-delay:-${age}ms` : "";
    return `<div class="banner ${b.level}${b.code && b.code.startsWith("geo_") ? " geo" : ""}${flash}" data-snz="${esc(k)}" title="Click: pause 15 min · Right-click: more dismiss options">${esc(b.message)}</div>`;
  }).join("");
  for (const k of bannerSeen.keys()) if (!keep.has(k)) bannerSeen.delete(k);   // gone: flashes again if it returns
}
const FLASH_MS = 5000;
const bannerSeen = new Map();       // alert key -> when it first appeared

// The payload only arrives every second or two; this keeps the H4 countdown
// moving smoothly in between, ticking against a real epoch rather than
// decrementing a number (which would drift if a payload were missed).
let candleTick = null;
function startCandleTick() {
  if (candleTick) return;
  candleTick = setInterval(() => {
    document.querySelectorAll(".js-candle").forEach((n) => {
      const at = Number(n.dataset.at);
      if (!at) return;
      const left = at - Date.now() / 1000;
      n.textContent = left > 0 ? fmtDur(left) : "closing";
    });
  }, 1000);
}

subscribe((live) => {
  renderChrome(live);
  updateWatchbar(live);
  if (VIEWS[current].live) {
    VIEWS[current].mod.render($(`#view-${current}`), live);
  }
});

// The account on screen has its MT5 terminal closed: say so at the top of the dashboard,
// with a button that starts that account's terminal and reloads once the desk reconnects.
function showTerminalClosed(acct) {
  const nm = esc(acct.name.split(" ···")[0]);
  const bar = document.createElement("div");
  bar.className = "term-closed";
  bar.innerHTML = `<div class="tc-txt"><b>${nm} terminal is closed</b>` +
    `<span>This desk is offline — no prices, positions or copying until the terminal is open.</span></div>` +
    `<button type="button" class="term-btn" id="term-open">▶ Open ${nm} terminal</button>`;
  $(".topbar").after(bar);
  const b = bar.querySelector("#term-open");
  b.onclick = async () => {
    b.disabled = true;
    b.textContent = "Opening terminal…";
    try {
      const r = await api.openTerminal(acct.me ? "self" : acct.id);
      toast(r.msg || "Terminal starting", r.ok ? "ok" : "err");
      if (!r.ok) { b.disabled = false; b.textContent = "▶ Retry"; return; }
      for (let i = 0; i < 20; i++) {          // wait for the desk to reconnect, then refresh
        await new Promise((res) => setTimeout(res, 3000));
        const now = await api.accounts().catch(() => []);
        if (now.some((a) => a.id === acct.id && a.online)) { toast("Terminal connected", "ok"); location.reload(); return; }
      }
      b.textContent = "Terminal open — log in to the account in MT5";
    } catch (err) {
      toast(`Couldn't open the terminal: ${err.message}`, "err");
      b.disabled = false;
      b.textContent = "▶ Retry";
    }
  };
}

// The account on screen has no desk running at all (its window was never started or was closed):
// offer to start it from here -- the desk serving this page runs that account's own start_*.bat.
function showDeskDown(acct) {
  const nm = esc(acct.name.split(" ···")[0]);
  const bar = document.createElement("div");
  bar.className = "term-closed";
  bar.innerHTML = `<div class="tc-txt"><b>${nm} desk is not running</b>` +
    `<span>Nothing from this account shows here, and what its desk runs (Copy Trade, auto-manage) is stopped until it is started.</span></div>` +
    `<button type="button" class="term-btn" id="desk-start">▶ Start ${nm} desk</button>`;
  $(".topbar").after(bar);
  const b = bar.querySelector("#desk-start");
  b.onclick = async () => {
    if (!confirm(`Start the ${acct.name.split(" ···")[0]} desk?\n\nIt opens in its own minimised window on the PC, like ` +
      `start_all_desks.bat. Whatever it runs (Copy Trade, auto-manage) works again once it is up.`)) return;
    b.disabled = true;
    b.textContent = "Starting desk…";
    try {
      const r = await api.startDesk(acct.id);
      toast(r.msg || "Desk starting", "ok");
      for (let i = 0; i < 25; i++) {          // wait for it to answer, then show it
        await new Promise((res) => setTimeout(res, 2000));
        const now = await api.accounts().catch(() => []);
        if (now.some((a) => a.id === acct.id && a.desk_up)) { toast(`${nm} desk is running`, "ok"); location.reload(); return; }
      }
      toast("It hasn't answered after 50 s: check its window on the PC", "err");
    } catch (err) {
      toast(`Couldn't start the desk: ${err.message}`, "err");
    }
    b.disabled = false;
    b.textContent = "▶ Retry";
  };
}

// Account switcher: shown only when more than one account is configured.
(async function initAccounts() {
  try {
    const list = await api.accounts();
    const isCur = (a) => (acctId === "self" ? a.me : a.id === acctId);
    const me = list.find(isCur) || list.find((a) => a.me) || list[0];
    document.body.classList.toggle("ro", !!me.read_only);
    if (!me.online) (me.me || me.desk_up ? showTerminalClosed : showDeskDown)(me);
    const sel = $("#acct-switch");
    // the last entry adds a new Exness / Vantage / any-broker MT5 account (js/addaccount.js). The desk SERVING this page
    // does the work, so it is hidden only when that desk is track-only (it can't change anything).
    const host = list.find((a) => a.me) || me;
    const canAdd = !host.read_only;
    sel.innerHTML = list.map((a) => `<option value="${esc(a.id)}"${a === me ? " selected" : ""}>` +
      `${esc(a.name)}${a.online ? "" : a.desk_up ? " · terminal closed" : " · desk not running (pick to start)"}` +
      `${a.read_only && a.desk_up ? " · track-only" : ""}</option>`).join("")
      + (canAdd ? `<option value="__add">＋ Add account (Exness / Vantage)…</option>` : "")
      + (canAdd && list.some((a) => !a.me) ? `<option value="__remove">－ Remove an account…</option>` : "");
    if (list.length < 2 && !canAdd) return;
    sel.hidden = false;
    // On a phone the sidebar becomes the bottom tab bar; keep the switcher up in the top bar.
    const phone = matchMedia("(max-width: 860px)");
    const place = () => {
      const slot = phone.matches ? $(".topbar-title") : $(".sidebar .brand");
      if (slot && sel.parentElement !== slot.parentElement && phone.matches) slot.appendChild(sel);
      else if (!phone.matches && !$(".sidebar").contains(sel)) $(".sidebar .brand").after(sel);
    };
    place();
    phone.addEventListener("change", place);
    sel.onchange = () => {
      if (sel.value === "__add") {
        sel.value = me.id;                                 // the drop-down stays on this account
        openAddAccount(list.map((a) => a.name));
        return;
      }
      if (sel.value === "__remove") {
        sel.value = me.id;
        openRemoveAccount(list, me.me ? null : me.id);
        return;
      }
      const pick = list.find((a) => a.id === sel.value);
      try { sessionStorage.setItem("vd.acct", pick && pick.me ? "self" : sel.value); } catch { /* private mode */ }
      location.reload();
    };
  } catch { /* offline: stay on this account */ }
})();

connect();
try { initBackground(); } catch { /* no canvas: the plain background stays */ }
initWatchbar();
initBiasBar();
initDismissMenu();
// top bar: click the Floating P&L to jump to the Live Trades page
document.getElementById("topbar-stats")?.addEventListener("click", (e) => {
  const t = e.target.closest("[data-goto]");
  if (t) document.querySelector(`a[data-view="${t.dataset.goto}"]`)?.click();
});
// sideways strips (bottom menu in a narrow window, tab rows): a normal mouse wheel only
// scrolls up/down, so turn it into left/right while the pointer is over a strip that overflows
document.addEventListener("wheel", (e) => {
  if (e.ctrlKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;   // pinch-zoom / trackpad already sideways
  const s = e.target.closest(".nav, .calc-tabs, .ec-ranges");
  if (!s || s.scrollWidth <= s.clientWidth + 1) return;
  const before = s.scrollLeft;
  s.scrollLeft += e.deltaMode === 1 ? e.deltaY * 30 : e.deltaY;
  if (s.scrollLeft !== before) e.preventDefault();                   // at either end, let the page scroll
}, { passive: false });
startCandleTick();
show("overview");
