// Daily report add-ons: bots vs manual, which setups pay, and how far the market moved.
//
// MT5 has no "setup" field, so a setup is read off what every trade already carries:
// the session it was opened in, its direction, how long it was held and how it ended.
import { money, pnlClass, num, esc, sourceOf, closedBy } from "../util.js";
import { api } from "../api.js";

const lsGet = (k, d) => { try { return localStorage.getItem(k) || d; } catch { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };

let scope = lsGet("vd.bdScope", "day");          // "day" = the selected day, "30d" = every day loaded, "all" = full history
// "All": the journal's whole history (400 days), fetched on demand and kept for a minute
let allDays = null, allAt = 0, allLoading = null, allMeta = null;
export async function loadAll() {
  if (allDays && Date.now() - allAt < 60000) return allDays;
  if (!allLoading) {
    allLoading = api.journal(400).then((j) => {
      allDays = j.days || []; allMeta = { archived: j.archived || [], lifetime: j.lifetime || null };
      allAt = Date.now(); return allDays; })
      .finally(() => { allLoading = null; });
  }
  return allLoading;
}
// "All accounts": every online desk's whole history in one pool (the host desk's /api/setups/all), kept a minute
let accts = null, acctsAt = 0, acctsLoading = null;
function loadAccts() {
  if (accts && Date.now() - acctsAt < 60000) return Promise.resolve(accts);
  if (!acctsLoading) {
    acctsLoading = api.setupsAll().then((r) => { accts = r; acctsAt = Date.now(); return r; })
      .finally(() => { acctsLoading = null; });
  }
  return acctsLoading;
}
const shortName = (n) => String(n || "").split(" ···")[0];
let groupBy = lsGet("vd.bdGroup2", "bot");   // "2": a pick made before "Bot setups" existed is not kept

// ---- how each trade is classified -----------------------------------------------
export function whoOf(c) {
  if (c.magic === 0) return "Manual (you)";
  if (c.magic === 566001) return "Dashboard / copy";
  return "Bot · " + sourceOf(c.magic).label;
}
const isBot = (c) => c.magic !== 0 && c.magic !== 566001;

// UTC hour of the ENTRY (deal times are broker-stamped, so take the server offset off)
function sessionOf(c, offH) {
  if (!c.entry_time) return "Unknown session";
  const h = new Date((c.entry_time - (offH || 0) * 3600) * 1000).getUTCHours();
  if (h < 7) return "Asia (00–07 UTC)";
  if (h < 12) return "London (07–12 UTC)";
  if (h < 16) return "New York open (12–16 UTC)";
  if (h < 21) return "New York afternoon (16–21 UTC)";
  return "Late / rollover (21–24 UTC)";
}
function holdOf(c) {
  if (!c.entry_time) return "Unknown hold";
  const m = (c.time - c.entry_time) / 60;
  return m < 5 ? "Scalp < 5 min" : m < 30 ? "5–30 min" : m < 240 ? "30 min – 4 h" : "Over 4 h";
}
const sideOf = (c) => (c.side === "buy" ? "Buy" : c.side === "sell" ? "Sell" : "—");

// "Bot setups": the setup a bot wrote into its order comment ("GSP9 CME reclaim"), read off the trade's
// OPENING deal by the backend (stats.setup_of). One row per position: a bot that scales out closes a
// trade in pieces, and counting every piece would inflate the trade count and the win rate.
const NO_SETUP = ["Untagged", "Manual trades", "No setup comment"];      // not setups: never ranked, listed last
// some bots stamp each order with a time or ticket ("TWS_SCALP_MEDIUM_1794430690_L3"): drop long numbers so
// those group into one setup ("TWS_SCALP_MEDIUM_L3") instead of one row per trade
const setupKey = (s) => s.replace(/[_\s#:-]*\d{6,}/g, "").trim() || s;
const GROUPS = {
  bot:     { label: "Bot setups", noun: "setup", perPos: true,
             key: (c) => (c.setup ? setupKey(c.setup) : c.magic === 0 ? "Manual trades" : "No setup comment") },
  tag:     { label: "My tags", noun: "tag", key: (c) => c.tag || "Untagged" },
  setup:   { label: "Setup (session × side)", noun: "setup", key: (c, o) => `${sideOf(c)} · ${sessionOf(c, o).replace(/ \(.*/, "")}` },
  session: { label: "Session", noun: "session", key: (c, o) => sessionOf(c, o) },
  side:    { label: "Direction", noun: "direction", key: (c) => sideOf(c) },
  hold:    { label: "Hold time", noun: "hold time", key: (c) => holdOf(c) },
  exit:    { label: "How it closed", noun: "way of closing", key: (c) => closedBy(c).label },
  symbol:  { label: "Symbol", noun: "symbol", key: (c) => c.symbol },
};
if (!GROUPS[groupBy]) groupBy = "setup";
let pickedGroup = (() => { try { return !!localStorage.getItem("vd.bdGroup2"); } catch { return false; } })();

// the closes of one position folded into one trade (P&L and lots added up, the last exit's time)
function byPosition(closes) {
  const m = new Map();
  for (const c of closes) {
    const k = `${c.acct_id || ""}:${c.position_id || `t${c.ticket}`}`;
    const t = m.get(k);
    if (!t) { m.set(k, { ...c, exits: 1 }); continue; }
    t.pnl += c.pnl; t.volume = (t.volume || 0) + (c.volume || 0); t.exits += 1;
    if (c.time > t.time) t.time = c.time;
  }
  return [...m.values()];
}

function tally(closes, keyFn) {
  const m = new Map();
  for (const c of closes) {
    const k = keyFn(c);
    const r = m.get(k) || { key: k, n: 0, wins: 0, pnl: 0, gw: 0, gl: 0, lots: 0, by: new Map() };
    r.n += 1; r.pnl += c.pnl; r.lots += c.volume || 0;
    if (c.pnl > 0) { r.wins += 1; r.gw += c.pnl; } else r.gl += c.pnl;
    if (c.acct) {                                     // "All accounts": what each account made of it
      const b = r.by.get(c.acct) || { n: 0, wins: 0, pnl: 0 };
      b.n += 1; b.pnl += c.pnl; if (c.pnl > 0) b.wins += 1;
      r.by.set(c.acct, b);
    }
    m.set(k, r);
  }
  return [...m.values()].map((r) => ({
    ...r,
    wr: (r.wins / r.n) * 100,
    avgW: r.wins ? r.gw / r.wins : null,
    avgL: r.n - r.wins ? r.gl / (r.n - r.wins) : null,
    pf: r.gl < 0 ? r.gw / -r.gl : r.gw > 0 ? Infinity : null,
    exp: r.pnl / r.n,
  })).sort((a, b) => b.pnl - a.pnl);
}

const SMALL = 5;      // fewer trades than this: the win rate is mostly luck
function acctsCell(r) {
  return `<td class="bd-accts">${[...r.by].sort((a, b) => b[1].n - a[1].n).map(([name, b]) =>
    `<span class="bd-acct" title="${esc(name)}: ${b.n} trade${b.n > 1 ? "s" : ""}, ${b.wins} won (${Math.round((b.wins / b.n) * 100)}%)">${esc(shortName(name))}
      <b>${b.n}</b> · ${Math.round((b.wins / b.n) * 100)}% · <span class="${pnlClass(b.pnl)}">${money(b.pnl, { sign: true })}</span></span>`).join("")}</td>`;
}
function rowsHtml(rows, { best = false, byAcct = false } = {}) {
  const ranked = rows.filter((r) => !NO_SETUP.includes(r.key));  // "Untagged" / manual are not setups
  const top = best && ranked.length > 1 ? ranked[0] : null;
  const bottom = best && ranked.length > 1 ? ranked[ranked.length - 1] : null;
  return rows.map((r) => {
    const tag = r === top && r.pnl > 0 ? ` <span class="bd-tag pos">best</span>`
      : r === bottom && r.pnl < 0 ? ` <span class="bd-tag neg">worst</span>` : "";
    return `<tr class="${r.n < SMALL ? "bd-small" : ""}">
      <td>${esc(r.key)}${tag}</td>
      <td class="mono">${r.n}</td>
      <td class="mono">${r.wins}W / ${r.n - r.wins}L</td>
      <td><div class="bd-wr"><i style="width:${r.wr.toFixed(0)}%"></i></div><span class="mono">${r.wr.toFixed(0)}%</span></td>
      <td class="mono ${pnlClass(r.pnl)}"><b>${money(r.pnl, { sign: true })}</b></td>
      <td class="mono ${pnlClass(r.exp)}">${money(r.exp, { sign: true })}</td>
      <td class="mono pos">${r.avgW == null ? "—" : money(r.avgW)}</td>
      <td class="mono neg">${r.avgL == null ? "—" : money(r.avgL)}</td>
      <td class="mono">${r.pf == null ? "—" : r.pf === Infinity ? "∞" : r.pf > 100 ? "100+" : r.pf.toFixed(2)}</td>
      <td class="mono">${num(r.lots)}</td>${byAcct ? acctsCell(r) : ""}</tr>`;
  }).join("");
}
const theadHtml = (byAcct) => `<thead><tr><th></th><th>Trades</th><th>W / L</th><th>Win rate</th><th>P&amp;L</th>
  <th title="Average P&L per trade">Per trade</th><th>Avg win</th><th>Avg loss</th>
  <th title="Gross wins ÷ gross losses. Above 1 = makes money">Profit factor</th><th>Lots</th>${byAcct
    ? `<th title="Each account's share: trades · win rate · P&L">By account</th>` : ""}</tr></thead>`;

function scopeBtns() {
  return `<span class="eq-range" role="group" aria-label="Period">
    <button type="button" class="${scope === "day" ? "on" : ""}" data-bd-scope="day">This day</button><button
      type="button" class="${scope === "30d" ? "on" : ""}" data-bd-scope="30d" title="The 30 most recent days this account traded on">30 trading days</button><button
      type="button" class="${scope === "all" ? "on" : ""}" data-bd-scope="all">All</button><button
      type="button" class="${scope === "accts" ? "on" : ""}" data-bd-scope="accts" title="Every account's whole history together (accounts whose MT5 terminal is open)">All accounts</button></span>`;
}

// ---- the cards ------------------------------------------------------------------
export function breakdownHtml() {
  return `
  <div class="card" id="bd-move"><div class="card-title"><span>Market that day</span>
    <span class="mut" style="text-transform:none;letter-spacing:0;font-size:12px">broker daily candle</span></div>
    <div class="bd-body"><div class="empty-note">Loading the day's candles…</div></div></div>

  <div class="card" id="bd-who"><div class="card-title"><span>Bots vs manual</span>${scopeBtns()}</div>
    <div class="bd-body"></div></div>

  <div class="card" id="bd-setups"><div class="card-title"><span>Which setups make money</span>${scopeBtns()}</div>
    <div class="bd-groups">${Object.entries(GROUPS).map(([k, g]) =>
      `<button type="button" class="btn sm ${k === groupBy ? "" : "ghost"}" data-bd-group="${k}">${g.label}</button>`).join("")}</div>
    <div class="bd-body"></div></div>`;
}

export function fillBreakdown(el, ctx) {
  const { day, offH } = ctx;
  const rerender = () => fillBreakdown(el, ctx);
  let days = ctx.days;
  const byAcct = scope === "accts";
  if (scope === "all" || byAcct) {
    const fresh = byAcct ? accts && Date.now() - acctsAt < 60000 : allDays && Date.now() - allAt < 60000;
    if (!fresh) {
      el.querySelectorAll("#bd-who .bd-body, #bd-setups .bd-body").forEach((b) => {
        b.innerHTML = `<div class="empty-note">${byAcct ? "Loading every account's trade history…" : "Loading all trade history…"}</div>`; });
      el.querySelectorAll("[data-bd-scope]").forEach((b) => {
        b.classList.toggle("on", b.dataset.bdScope === scope);
        b.onclick = () => { scope = b.dataset.bdScope; lsSet("vd.bdScope", scope); rerender(); };
      });
      const want = scope;
      (byAcct ? loadAccts() : loadAll()).then(() => { if (el.isConnected && scope === want) rerender(); })
        .catch((e) => { el.querySelectorAll("#bd-who .bd-body, #bd-setups .bd-body").forEach((b) => {
          b.innerHTML = `<div class="empty-note">Couldn't load history: ${esc(e.message)}</div>`; }); });
      return;
    }
  }
  if (scope === "all") {
    // keep tags edited on this page in step with the cached history
    const tagOf = new Map(ctx.days.flatMap((d) => d.closes).map((c) => [c.position_id || c.ticket, c.tag]));
    days = allDays.map((d) => ({ ...d, closes: d.closes.map((c) => {
      const k = c.position_id || c.ticket;
      return tagOf.has(k) ? { ...c, tag: tagOf.get(k) } : c;
    }) }));
  }
  el.querySelectorAll("[data-bd-scope]").forEach((b) => b.classList.toggle("on", b.dataset.bdScope === scope));
  el.querySelectorAll("[data-bd-group]").forEach((b) => b.classList.toggle("ghost", b.dataset.bdGroup !== groupBy));
  const closes = scope === "day" ? day.closes : byAcct ? accts.closes || [] : days.flatMap((d) => d.closes);
  const nAcct = byAcct ? (accts.accounts || []).filter((a) => a.ok).length : 0;
  const period = scope === "day"
    ? new Date(day.date + "T00:00:00").toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })
    : byAcct ? `all history · ${nAcct} account${nAcct === 1 ? "" : "s"}`
    : `${scope === "all" ? "all history" : "last"} ${days.length} trading day${days.length > 1 ? "s" : ""}`.replace("all history ", "all history · ");
  // which accounts are in the pool, which aren't, and how copies are counted
  const acctNote = byAcct ? (() => {
    const A = accts.accounts || [];
    const inc = A.filter((a) => a.ok).map((a) => `${esc(shortName(a.name))} (${a.trades})`);
    const off = A.filter((a) => !a.ok).map((a) => `${esc(shortName(a.name))}: ${esc(a.error || "offline")}`);
    const old = A.filter((a) => a.ok && a.old).map((a) => esc(shortName(a.name)));
    const cent = A.filter((a) => a.ok && a.cent).map((a) => esc(shortName(a.name)));
    return `<div class="mut bd-note">Accounts in this table (closed trades): ${inc.join(", ") || "none"}.
      ${off.length ? `Not included: ${off.join("; ")}.` : ""}
      ${cent.length ? `<br><b>${cent.join(", ")}</b>: cent account${cent.length > 1 ? "s" : ""} (USC), so ${cent.length > 1 ? "their" : "its"} P&amp;L is shown in dollars here (÷100).` : ""}
      ${old.length ? `<br><b>${old.join(", ")}</b>: setup names appear after that desk restarts (it is still running the version from before setups were read).` : ""}
      ${closes.some((c) => c.copied_from) ? "<br>Copy Trade copies take their source trade's setup, so a copied signal counts once on each account that traded it." : ""}</div>`;
  })() : "";
  // All and 30 trading days are the same trades until the account has traded on more than 30 days
  const sameAsAll = scope !== "day" && !byAcct && days.length <= 30
    ? `<div class="mut bd-note">This account has traded on only ${days.length} day${days.length > 1 ? "s" : ""} in total, so
       <b>30 trading days</b> and <b>All</b> show the same ${closes.length} trades.</div>` : "";
  const note = (rows) => rows.some((r) => r.n < SMALL)
    ? `<div class="mut bd-note">Faded rows have fewer than ${SMALL} trades, so their win rate is mostly luck.
       ${scope === "day" ? "Switch to <b>30 trading days</b> or <b>All</b> for a real read." : ""}</div>` : "";

  // bots vs manual
  const who = tally(closes, whoOf);
  const bots = closes.filter(isBot);
  const botLine = !bots.length
    ? `<div class="mut bd-note">No bot trades in ${esc(period)}: every trade here was opened by hand or by the dashboard.</div>`
    : (() => {
      const b = tally(bots, () => "All bots")[0];
      const m = tally(closes.filter((c) => !isBot(c)), () => "You")[0];
      return `<div class="bd-vs">
        <div><span class="mut">All bots</span><b class="${pnlClass(b.pnl)}">${money(b.pnl, { sign: true })}</b>
          <span class="mut">${b.n} trades · ${b.wr.toFixed(0)}% win</span></div>
        <div><span class="mut">You + dashboard</span><b class="${m ? pnlClass(m.pnl) : "mut"}">${m ? money(m.pnl, { sign: true }) : "—"}</b>
          <span class="mut">${m ? `${m.n} trades · ${m.wr.toFixed(0)}% win` : "no trades"}</span></div></div>`;
    })();
  // All = the whole account: add what the broker archived (net only) and the money in / out
  let lifeLine = "";
  if (scope === "all" && allMeta) {
    const arch = allMeta.archived.reduce((a, x) => a + x.pnl, 0);
    const listed = closes.reduce((a, c) => a + c.pnl, 0);
    const L = allMeta.lifetime;
    const since = L?.first_deal ? new Date(L.first_deal * 1000).toLocaleDateString([], { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" }) : "the start";
    const first = days.length ? new Date(days[days.length - 1].date + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" }) : "";
    lifeLine = `<div class="bd-life">
      <div><span class="mut">Whole account since ${esc(since)}</span>
        <b class="${pnlClass(arch + listed)}">${money(arch + listed, { sign: true })}</b>
        <span class="mut">trading result</span></div>
      ${arch ? `<div><span class="mut">Archived by the broker${first ? " (trades before " + esc(first) + ")" : ""}</span>
        <b class="${pnlClass(arch)}">${money(arch, { sign: true })}</b>
        <span class="mut">net only: the individual trades were deleted, so they are not in the tables below</span></div>` : ""}
      <div><span class="mut">Trades below (${closes.length})</span>
        <b class="${pnlClass(listed)}">${money(listed, { sign: true })}</b>
        <span class="mut">bots + manual</span></div>
      ${L ? `<div><span class="mut">Money in / out</span>
        <b>${money(L.deposits)} in · ${money(Math.abs(L.withdrawals))} out</b>
        <span class="mut">balance now ${money(L.balance)}</span></div>` : ""}
    </div>`;
  }
  el.querySelector("#bd-who .bd-body").innerHTML = closes.length
    ? `${lifeLine}${botLine}<div class="table-wrap"><table class="bd-table">${theadHtml(byAcct)}<tbody>${rowsHtml(who, { byAcct })}</tbody></table></div>${note(who)}${sameAsAll}`
    : `<div class="empty-note">No closed trades.</div>`;

  // setups
  // unless you picked a grouping yourself: open on the bot's own setup names when its trades carry them,
  // else on your own tags once you have tagged trades
  if (!pickedGroup && (closes.some((c) => c.setup) || closes.some((c) => c.tag))) {
    groupBy = closes.some((c) => c.setup) ? "bot" : "tag";
    el.querySelectorAll("[data-bd-group]").forEach((b) => b.classList.toggle("ghost", b.dataset.bdGroup !== groupBy));
  }
  const g = GROUPS[groupBy];
  const untaggedNote = groupBy === "tag" && closes.some((c) => !c.tag)
    ? `<div class="mut bd-note">Tag a trade in <b>By symbol</b> below: open a symbol and click <b>+ tag</b> on the trade.</div>`
    : groupBy === "bot" ? `<div class="mut bd-note">The setup is the name the bot wrote in its order comment (MT5's Comment column).
       One row per trade: a trade the bot closed in pieces counts once, with the pieces added up.
       ${closes.some((c) => c.setup) ? "" : "<b>No trade in this period carries a bot setup comment.</b>"}</div>` : "";
  const rows = tally(g.perPos ? byPosition(closes) : closes, (c) => g.key(c, offH));
  rows.sort((a, b) => NO_SETUP.includes(a.key) - NO_SETUP.includes(b.key));   // manual / untagged go last
  const best = rows.find((r) => !NO_SETUP.includes(r.key));
  const head = best && best.pnl > 0
    ? `<div class="bd-note">Best ${esc(g.noun)} in ${esc(period)}: <b>${esc(best.key)}</b>
        <b class="pos">${money(best.pnl, { sign: true })}</b> from ${best.n} trade${best.n > 1 ? "s" : ""} (${best.wr.toFixed(0)}% win).</div>`
    : closes.length && !(groupBy === "tag" && !best)
      ? `<div class="bd-note neg">Nothing made money in ${esc(period)}.</div>` : "";
  el.querySelector("#bd-setups .bd-body").innerHTML = closes.length
    ? `${head}<div class="table-wrap"><table class="bd-table">${theadHtml(byAcct)}<tbody>${rowsHtml(rows, { best: true, byAcct })}</tbody></table></div>${note(rows)}${untaggedNote}${acctNote}`
    : `<div class="empty-note">No closed trades.</div>`;

  el.querySelectorAll("[data-bd-scope]").forEach((b) => b.onclick = () => {
    scope = b.dataset.bdScope; lsSet("vd.bdScope", scope); rerender();
  });
  el.querySelectorAll("[data-bd-group]").forEach((b) => b.onclick = () => {
    groupBy = b.dataset.bdGroup; pickedGroup = true; lsSet("vd.bdGroup2", groupBy); rerender();
  });
}

// ---- how far the market moved ---------------------------------------------------
const pxFmt = (v, ref) => num(v, ref >= 1000 ? 2 : ref >= 10 ? 3 : 5);

export async function fillMarketMove(el, day) {
  const box = el.querySelector("#bd-move .bd-body");
  if (!box) return;
  const syms = [...new Set(day.closes.map((c) => c.symbol))];
  if (!syms.length) syms.push("XAUUSD");
  const ago = Math.ceil((Date.now() / 1000 - Date.parse(day.date + "T00:00:00Z") / 1000) / 86400) + 5;
  const rows = await Promise.all(syms.map(async (s) => {
    try {
      const r = await api.candles(s, "D1", Math.max(10, Math.min(ago, 400)));
      const b = (r.bars || []).find((x) => new Date(x.time * 1000).toISOString().slice(0, 10) === day.date);
      return { s, b };
    } catch { return { s, b: null }; }
  }));
  if (!box.isConnected) return;
  box.innerHTML = `<div class="table-wrap"><table class="bd-table">
    <thead><tr><th>Symbol</th><th>Open</th><th>High</th><th>Low</th><th>Close</th>
      <th title="Close minus open">Day move</th><th title="High minus low: the most you could have caught">Day range</th>
      <th>Your trades</th><th title="Your buys vs your sells that day">Buys / sells P&amp;L</th></tr></thead>
    <tbody>${rows.map(({ s, b }) => {
      const mine = day.closes.filter((c) => c.symbol === s);
      const buy = mine.filter((c) => c.side === "buy").reduce((t, c) => t + c.pnl, 0);
      const sell = mine.filter((c) => c.side === "sell").reduce((t, c) => t + c.pnl, 0);
      const nb = mine.filter((c) => c.side === "buy").length, ns = mine.length - nb;
      const pnl = mine.reduce((t, c) => t + c.pnl, 0);
      if (!b) return `<tr><td><b>${esc(s)}</b></td><td colspan="6" class="mut">no daily candle for this day (MT5 not connected, or the broker has no history that far back)</td>
        <td class="mono ${pnlClass(pnl)}">${money(pnl, { sign: true })}</td><td></td></tr>`;
      const mv = b.close - b.open, rg = b.high - b.low;
      const up = mv >= 0;
      return `<tr>
        <td><b>${esc(s)}</b> <span class="bd-tag ${up ? "pos" : "neg"}">${up ? "▲ up day" : "▼ down day"}</span></td>
        <td class="mono">${pxFmt(b.open, b.open)}</td><td class="mono">${pxFmt(b.high, b.open)}</td>
        <td class="mono">${pxFmt(b.low, b.open)}</td><td class="mono">${pxFmt(b.close, b.open)}</td>
        <td class="mono ${up ? "pos" : "neg"}"><b>${mv >= 0 ? "+" : ""}${pxFmt(mv, b.open)}</b> (${mv >= 0 ? "+" : ""}${(mv / b.open * 100).toFixed(2)}%)</td>
        <td class="mono">${pxFmt(rg, b.open)} (${(rg / b.open * 100).toFixed(2)}%)</td>
        <td class="mono ${pnlClass(pnl)}">${mine.length ? `${mine.length} · ${money(pnl, { sign: true })}` : "—"}</td>
        <td class="mono">${mine.length ? `<span class="${pnlClass(buy)}">${nb} buy ${money(buy, { sign: true })}</span> /
          <span class="${pnlClass(sell)}">${ns} sell ${money(sell, { sign: true })}</span>` : "—"}</td></tr>`;
    }).join("")}</tbody></table></div>
    <div class="mut bd-note">Day = the broker's trading day (same days as the report). The range is the whole high-to-low
      distance; the move is where it closed versus where it opened.</div>`;
}
