// Hot News: live headline wire (news feeds + data prints + fast MT5 moves).
// Filters: Hot only + categories (multi-select), timezone, search; sound on new hot headlines.
import { esc, toast, tzDay, tzTime, tzSelect, localTz, dayTitle, EST, goldChip } from "../util.js";
import { api } from "../api.js";
import * as sound from "../alertsound.js";

const CATS = ["Data", "Central banks", "Government", "Geopolitics", "Markets", "Other"];
const ls = (k, d) => { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } };

let viewEl = null;
let timer = null;
let items = [];
let live = false;
let seen = null;                      // ids already shown (null = first load: no sound/flash)
let fresh = new Set();                // ids that arrived on the last poll (flash)
let hotOnly = ls("vd.hn.hot", false);
let nasOnly = ls("vd.hn.nas", false);
let iranOnly = ls("vd.hn.iran", false);
let geo = null;                       // today's Iran / war summary (from /api/iranbrief)
let bias = null;                      // today's NAS100 summary (from /api/newsbias)
let cats = new Set(ls("vd.hn.cats", []));
let soundOn = ls("vd.hn.sound", false);
let tz = ls("vd.hn.tz2", EST);          // Eastern Time by default (pick another in the box)
let q = "";
let limit = 300;

function visible() {
  const needle = q.trim().toLowerCase();
  return items.filter((i) => (!hotOnly || i.hot) && (!nasOnly || i.nas) && (!iranOnly || i.iran) && (!cats.size || cats.has(i.category))
    && (!needle || i.title.toLowerCase().includes(needle) || i.source.toLowerCase().includes(needle)));
}

function counts() {
  const c = Object.fromEntries(CATS.map((k) => [k, 0]));
  let hot = 0, nas = 0, iran = 0;
  const today = tzDay(Date.now() / 1000, tz);
  for (const i of items) {
    c[i.category in c ? i.category : "Other"]++; if (i.hot) hot++;
    if (i.nas && tzDay(i.ts, tz) === today) nas++;
    if (i.iran && tzDay(i.ts, tz) === today) iran++;
  }
  return { c, hot, nas, iran };
}

function rowHtml(i) {
  const src = i.link ? `<a class="hn-src" href="${esc(i.link)}" target="_blank" rel="noopener noreferrer">Source ↗</a>` : "";
  return `<div class="hn-row${i.hot ? " hot" : ""}${fresh.has(i.id) ? " fresh" : ""}">
    <div class="hn-time">${tzTime(i.ts, tz)}</div>
    <div class="hn-dot"></div>
    <div class="hn-body">
      <div class="hn-title">${esc(i.title)}${goldChip(i)}</div>
      <div class="hn-tags"><span class="hn-tag">${esc(i.source)}</span>${i.state ? `<span class="hn-tag state">STATE MEDIA</span>` : ""}
        <span class="hn-cat">${esc(i.category)}</span>${i.iran ? `<span class="hn-tag iran ${i.iran}">${i.geo === "War" ? "WAR ⚔" : "IRAN" + (i.iran === "danger" ? " ⚠" : "")}</span>` : ""}${i.nas === "bear" ? `<span class="hn-tag nas bear">NAS100 ▼</span>` : i.nas === "bull" ? `<span class="hn-tag nas bull">NAS100 ▲</span>` : ""}${src}</div>
    </div></div>`;
}

function nasSummary() {
  if (!nasOnly) return "";
  const b = bias;
  if (!b) return `<div class="hn-nas"><div class="mut">Reading today's NAS100 headlines…</div></div>`;
  const bear = b.lean === "bearish", bull = b.lean === "bullish";
  const p = b.price && b.price.day_pct != null ? `${b.price.day_pct > 0 ? "+" : ""}${b.price.day_pct.toFixed(2)}%` : null;
  const themes = b.themes.map(([n, c]) => `<span class="hn-nas-t ${n.startsWith("+") ? "bull" : "bear"}">${esc(n.replace(/^\+/, ""))} <b>${c}</b></span>`).join("");
  const verdict = b.lean === "neutral" || b.strength === "none" || b.strength === "weak"
    ? "No clear direction from today's headlines yet."
    : `Today's headline flow is <b class="${bear ? "neg" : "pos"}">${bear ? "BEARISH ▼" : "BULLISH ▲"} (${esc(b.strength)})</b> for NAS100 — it favours ${bear ? "shorts" : "longs"}.`;
  const priceLine = !p ? "" : b.price_check === "confirms"
    ? `<span class="pos">✓ Price agrees: NAS100 ${p} since midnight.</span>`
    : b.price_check === "against" ? `<span class="warn-t">⚠ Price disagrees: NAS100 ${p} since midnight — the headlines may already be priced in.</span>`
      : `NAS100 ${p} since midnight.`;
  return `<div class="hn-nas ${bear ? "bear" : bull ? "bull" : ""}">
    <div class="hn-nas-head">${bear ? "📉" : bull ? "📈" : "📊"} <b>NAS100 today</b>
      <span class="mut">${b.count} market-moving headlines · bearish ${b.bear_pts} vs bullish ${b.bull_pts} points</span></div>
    <div class="hn-nas-v">${verdict} ${priceLine}</div>
    <div class="hn-nas-ts">${themes}</div>
    <div class="hn-nas-foot mut">A bias, not an entry: much of the move can be done by the time it is in the news. Trade it only on your own setup, with a stop.</div>
  </div>`;
}

async function loadBias() {
  try {
    const d = new Date(); d.setHours(0, 0, 0, 0);
    bias = await api.newsBias(Math.floor(d.getTime() / 1000));
  } catch { /* keep the last one */ }
  draw();
}

function geoSummary() {
  if (!iranOnly) return "";
  const b = geo;
  if (!b) return `<div class="hn-nas"><div class="mut">Reading today's Iran and war headlines…</div></div>`;
  const pct = (k) => { const p = b.prices?.[k]?.pct; return p == null ? "—" : `${p > 0 ? "+" : ""}${p.toFixed(2)}%`; };
  const toneTxt = { escalation: "ESCALATION ▲", "de-escalation": "DE-ESCALATION ▼", mixed: "MIXED", quiet: "QUIET" }[b.tone];
  const cls = b.tone === "escalation" ? "bear" : b.tone === "de-escalation" ? "bull" : "";
  const what = b.tone === "escalation"
    ? "Escalation usually lifts <b>oil and gold</b> and weighs on stocks (NAS100)."
    : b.tone === "de-escalation" ? "De-escalation usually cools <b>oil and gold</b> and helps stocks." : "No clear direction from today's headlines.";
  const check = b.price_check === "confirms" ? `<span class="pos">✓ Oil and gold are moving that way.</span>`
    : b.price_check === "partly" ? `<span class="warn-t">Only one of oil / gold is moving that way.</span>`
      : b.price_check === "against" ? `<span class="warn-t">⚠ Oil and gold are moving the other way — likely priced in.</span>` : "";
  return `<div class="hn-nas ${cls}">
    <div class="hn-nas-head">⚔ <b>Iran &amp; war today</b>
      <span class="mut">${b.count} major headlines · Iran ${b.topics?.Iran ?? 0} · other wars ${b.topics?.War ?? 0} ·
        ${b.escalation} escalation / ${b.de_escalation} de-escalation</span></div>
    <div class="hn-nas-v">Tone: <b class="${cls === "bear" ? "neg" : cls === "bull" ? "pos" : ""}">${toneTxt}</b>. ${what} ${check}</div>
    <div class="hn-nas-ts"><span class="hn-nas-t">Oil ${pct("OIL")} since midnight</span><span class="hn-nas-t">Gold ${pct("GOLD")}</span><span class="hn-nas-t">NAS100 ${pct("NAS")}</span></div>
    <div class="hn-nas-foot mut">These headlines also pop up as alerts on every page (right-click an alert to dismiss).</div>
  </div>`;
}

async function loadGeo() {
  try {
    const d = new Date(); d.setHours(0, 0, 0, 0);
    geo = await api.iranBrief(Math.floor(d.getTime() / 1000));
  } catch { /* keep the last one */ }
  draw();
}

function listHtml() {
  const vis = visible();
  if (!vis.length) return `<div class="empty-note">${items.length ? "No headlines match the filters." : "Loading headlines…"}</div>`;
  const today = tzDay(Date.now() / 1000, tz);
  const shown = vis.slice(0, limit);
  const byDay = new Map();
  for (const i of shown) {
    const d = tzDay(i.ts, tz);
    if (!byDay.has(d)) byDay.set(d, []);
    byDay.get(d).push(i);
  }
  const total = new Map();
  for (const i of vis) { const d = tzDay(i.ts, tz); total.set(d, (total.get(d) || 0) + 1); }
  let html = "";
  for (const [d, list] of byDay) {
    html += `<div class="hn-day"><b>${dayTitle(d)}</b>${d === today ? `<span class="hn-today">Today</span>` : ""}
      <span class="mut">${total.get(d)} headlines</span></div>${list.map(rowHtml).join("")}`;
  }
  if (vis.length > limit) html += `<button class="btn ghost hn-more" id="hn-more">Show ${Math.min(300, vis.length - limit)} more</button>`;
  return html;
}

function toolbarHtml() {
  const { c, hot, nas, iran } = counts();
  const chip = (key, label, n, on) =>
    `<button type="button" class="hn-chip${on ? " on" : ""}" data-cat="${esc(key)}">${label} <span>${n}</span></button>`;
  return `<span class="hn-live${live ? " on" : ""}" title="${live ? "Feeds updating" : "Waiting for feeds"}"><i></i>Live</span>
    <button type="button" class="hn-chip hotchip${hotOnly ? " on" : ""}" data-hot="1">🔥 Hot only <span>${hot}</span></button>
    <button type="button" class="hn-chip naschip${nasOnly ? " on" : ""}" data-nas="1" title="Headlines that move the Nasdaq, with today's bias">📉 NAS100 <span>${nas}</span></button>
    <button type="button" class="hn-chip iranchip${iranOnly ? " on" : ""}" data-iran="1" title="Major Iran and war headlines (these also raise a dashboard alert)">⚔ Iran / War <span>${iran}</span></button>
    ${CATS.map((k) => chip(k, k, c[k], cats.has(k))).join("")}
    <span class="hn-spacer"></span>
    <button type="button" class="hn-chip" data-sound="1" title="Beep on new hot headlines">${soundOn ? "🔊 Sound on" : "🔇 Sound off"}</button>
    <select class="hn-tz" data-tz="1">${tzSelect(tz)}</select>
    <input class="hn-q" type="search" placeholder="Find a headline…" value="${esc(q)}">`;
}

function draw() {
  if (!viewEl) return;
  const bar = viewEl.querySelector(".hn-bar");
  const list = viewEl.querySelector(".hn-list");
  if (!bar || !list) {
    viewEl.innerHTML = `<div class="card hn-card"><div class="hn-bar"></div><div class="hn-list"></div></div>`;
    return draw();
  }
  const qEl = bar.querySelector(".hn-q");
  const focus = qEl && document.activeElement === qEl;
  const caret = focus ? qEl.selectionStart : null;
  bar.innerHTML = toolbarHtml();
  if (focus) { const n = bar.querySelector(".hn-q"); n.focus(); n.setSelectionRange(caret, caret); }
  list.innerHTML = nasSummary() + geoSummary() + listHtml();
}

async function poll() {
  try {
    const r = await api.hotnews(72);
    const prev = seen;
    items = r.items || [];
    live = !!r.live;
    fresh = new Set();
    if (prev) {
      const newHot = [];
      for (const i of items) if (!prev.has(i.id)) { fresh.add(i.id); if (i.hot) newHot.push(i); }
      if (newHot.length && soundOn && !sound.isMuted()) sound.play("news");
    }
    seen = new Set(items.map((i) => i.id));
    if (nasOnly) loadBias();
    if (iranOnly) loadGeo();
    draw();
    if (!items.length && viewEl) setTimeout(() => viewEl && poll(), 3000);   // feeds still warming up
  } catch (e) {
    live = false;
    if (!items.length && viewEl) viewEl.querySelector(".hn-list") && (viewEl.querySelector(".hn-list").innerHTML =
      `<div class="empty-note">Couldn't load headlines: ${esc(e.message)}</div>`);
  }
}

function bind(el) {
  el.addEventListener("click", (e) => {
    const t = e.target.closest("[data-cat],[data-hot],[data-nas],[data-iran],[data-sound],#hn-more");
    if (!t) return;
    if (t.id === "hn-more") { limit += 300; draw(); return; }
    if (t.dataset.hot) { hotOnly = !hotOnly; lsSet("vd.hn.hot", hotOnly); }
    else if (t.dataset.iran) { iranOnly = !iranOnly; lsSet("vd.hn.iran", iranOnly); if (iranOnly) loadGeo(); }
    else if (t.dataset.nas) { nasOnly = !nasOnly; lsSet("vd.hn.nas", nasOnly); if (nasOnly) loadBias(); }
    else if (t.dataset.sound) {
      soundOn = !soundOn; lsSet("vd.hn.sound", soundOn);
      if (soundOn) { sound.unlock?.(); sound.play("news"); toast("Sound on: beeps on new hot headlines"); }
    } else if (t.dataset.cat) {
      const k = t.dataset.cat;
      if (cats.has(k)) cats.delete(k); else cats.add(k);
      lsSet("vd.hn.cats", [...cats]);
    }
    limit = 300;
    draw();
  });
  el.addEventListener("change", (e) => {
    if (e.target.matches("[data-tz]")) { tz = e.target.value; lsSet("vd.hn.tz2", tz); draw(); }
  });
  el.addEventListener("input", (e) => {
    if (e.target.matches(".hn-q")) { q = e.target.value; limit = 300; draw(); }
  });
}

export async function render(el) {
  teardown();
  viewEl = el;
  el.innerHTML = `<div class="card hn-card"><div class="hn-bar"></div><div class="hn-list"></div></div>`;
  if (!el.dataset.hnBound) { bind(el); el.dataset.hnBound = "1"; }
  draw();
  await poll();
  timer = setInterval(poll, 15000);
}

export function teardown() {
  clearInterval(timer); timer = null; viewEl = null; seen = null;
}
