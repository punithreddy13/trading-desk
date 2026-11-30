// Economic Calendar (all countries), like tradefuse's calendar page.
// Data: TradingView calendar (coverage, fast actuals) + ForexFactory (consensus forecasts,
// speeches, better/worse colours). Click an event: a drop-down panel with what it is, why it
// matters, how to read it, and a chart + table of its recent releases.
import { esc, tzDay, tzTime, tzSelect, tzLabel, tzMidnight, addDays, dayTitle, localTz, EST } from "../util.js";
import { api } from "../api.js";

const ls = (k, d) => { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } };
const RANGES = ["Yesterday", "Today", "Tomorrow", "This Week", "Next Week", "Custom dates"];
const MAJORS = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "CNY"];
const CATS = { lbr: "Labour", prce: "Prices & inflation", mny: "Central banks & money", gdp: "GDP & growth",
  bsnss: "Business", cnsm: "Consumer", hse: "Housing", trd: "Trade", enrg: "Energy", bnd: "Bonds & auctions",
  gov: "Government", speech: "Speeches", other: "Other" };
const IMP_OPTS = { all: [1, 2, 3], high: [3], medhigh: [2, 3], med: [2], low: [1] };
const IMP_LABEL = { all: "All", high: "High", medhigh: "Medium & High", med: "Medium", low: "Low" };

let viewEl = null;
let timer = null;
let tick = null;
let events = [];
let err = null;
let updatedAt = 0;
let range = ls("vd.ec.range", "Today");
let tz = ls("vd.ec.tz2", EST);          // Eastern Time by default
let mode = ls("vd.ec.mode", "countdown");
let curs = new Set(ls("vd.ec.curs", []));          // empty = all
let cat = ls("vd.ec.cat", "all");
let imp = ls("vd.ec.imp", "all");
let showFilters = ls("vd.ec.showf", false);
let curOpen = false;                                 // country drop-down open
let custom = ls("vd.ec.custom", null);
let q = "";
let openId = null;
const PAGE = 700;                                     // rows drawn at a time: a 6-month pick is ~12,000 events
let shown = PAGE, shownSig = "";
const details = new Map();                           // event id -> detail | "loading" | {error}
const moves = new Map();                             // event id -> {name, move} (after-release price move)

const regionName = (() => {
  let dn = null;
  try { dn = new Intl.DisplayNames(["en"], { type: "region" }); } catch { /* old browser */ }
  return (cc) => (cc === "EU" ? "Euro Area" : (dn && cc ? (() => { try { return dn.of(cc); } catch { return cc; } })() : cc || ""));
})();
const flag = (cc) => (cc && /^[A-Za-z]{2}$/.test(cc)
  ? `<img class="ec-flag" src="https://flagcdn.com/w20/${cc.toLowerCase()}.png" alt="" onerror="this.remove()">` : "");
const catOf = (e) => (e.category && CATS[e.category] ? e.category : "other");

function span() {
  const today = tzDay(Date.now() / 1000, tz);
  const dow = new Date(today + "T00:00:00Z").getUTCDay();
  const monday = addDays(today, -((dow + 6) % 7));
  switch (range) {
    case "Yesterday": return [addDays(today, -1), addDays(today, -1)];
    case "Tomorrow": return [addDays(today, 1), addDays(today, 1)];
    case "This Week": return [monday, addDays(monday, 6)];
    case "Next Week": return [addDays(monday, 7), addDays(monday, 13)];
    case "Custom dates": {
      const c = custom || { from: today, to: addDays(today, 6) };
      return c.from <= c.to ? [c.from, c.to] : [c.to, c.from];
    }
    default: return [today, today];
  }
}

function fmtVal(v, unit, scale) {
  if (v == null) return "—";
  const n = Math.abs(v) >= 1000 ? v.toLocaleString("en-US", { maximumFractionDigits: 3 })
    : String(Math.round(v * 1000) / 1000);
  if (unit === "%") return `${n}${scale || ""}%`;
  if (["$", "€", "£", "¥", "A$", "C$", "NZ$", "CHF"].includes(unit)) return `${v < 0 ? "-" : ""}${unit}${n.replace("-", "")}${scale || ""}`;
  return `${n}${scale || ""}${unit ? " " + unit : ""}`;
}
// Actual (TradingView) next to a ForexFactory forecast like "4.00%": give the actual the same number of
// decimals so the two columns read alike ("4.00%", not "4%")
function cellA(e) {
  if (e.actual == null) return esc(e.actual_txt || "—");
  const dec = (/^-?[\d,]*\.(\d+)\s*%$/.exec(e.forecast_txt || "") || [])[1]?.length;
  if (dec && e.unit === "%" && !e.scale) return `${e.actual.toFixed(dec)}%`;
  return fmtVal(e.actual, e.unit, e.scale);
}
const cellF = (e) => (e.forecast_txt ? esc(e.forecast_txt) : fmtVal(e.forecast, e.unit, e.scale));
const cellP = (e) => (e.previous_txt ? esc(e.previous_txt) : fmtVal(e.previous, e.unit, e.scale));

// ---- "If forecast is right": which way the currency (as its USD pair) and gold go -------------------
// Upcoming: the forecast vs the previous reading (stronger data than last time = currency up). Released:
// the actual vs the forecast, using ForexFactory's better/worse verdict when it has one. Lower-is-better
// releases (unemployment, jobless claims) are flipped. Gold is only called on US data (dollar up = gold
// down); other countries' data barely moves it. Rule-of-thumb, not a promise: a forecast is partly priced in.
const MULT = { K: 1e3, M: 1e6, B: 1e9, T: 1e12 };
const PAIR = { EUR: ["EURUSD", 1], GBP: ["GBPUSD", 1], AUD: ["AUDUSD", 1], NZD: ["NZDUSD", 1],
  CAD: ["USDCAD", -1], JPY: ["USDJPY", -1], CHF: ["USDCHF", -1], CNY: ["USDCNH", -1] };
function numTxt(t) {
  if (!t) return null;
  const rev = /rev\s*([^)]*)\)/i.exec(String(t));      // "1.40M (rev 1.41M)": the revised figure is the real previous
  const m = /(-?[\d,]*\.?\d+)\s*([KMBT])?/i.exec(rev ? rev[1] : String(t));
  return m ? parseFloat(m[1].replace(/,/g, "")) * (MULT[(m[2] || "").toUpperCase()] || 1) : null;
}
const numV = (v, sc) => (v == null ? null : v * (MULT[sc] || 1));
// each value with where it came from: ForexFactory text or TradingView number (their units can differ)
const fVal = (e) => (e.forecast_txt ? [numTxt(e.forecast_txt), "ff"] : [numV(e.forecast, e.scale), "tv"]);
const pVal = (e) => (e.previous_txt ? [numTxt(e.previous_txt), "ff"] : [numV(e.previous, e.scale), "tv"]);
const aVal = (e) => (e.actual != null ? [numV(e.actual, e.scale), "tv"] : [numTxt(e.actual_txt), "ff"]);
function cmp([x, sx], [y, sy]) {
  if (x == null || y == null || Number.isNaN(x) || Number.isNaN(y)) return null;
  if (sx !== sy && x && y && (Math.abs(x / y) > 20 || Math.abs(y / x) > 20)) return null;   // units don't match
  const tol = Math.max(Math.abs(x), Math.abs(y)) * 1e-9;
  return x > y + tol ? 1 : x < y - tol ? -1 : 0;
}
function fxKind(e) {
  const t = e.title || "";
  if (e.holiday) return null;
  if (/inventor|stocks change|storage|rig count/i.test(t)) return "oil";
  if (e.category === "speech" || /speaks|speech|testif|press conference/i.test(t)) return "tone";
  if (/minutes|statement|monetary policy (report|summary)/i.test(t) && e.forecast == null && !e.forecast_txt) return "tone";
  return "data";
}
// dir = +1 currency stronger / -1 weaker / 0 no change
function fxInfo(e) {
  const k = fxKind(e);
  if (!k) return null;
  if (k === "oil") return { state: "none", text: "moves oil, not FX" };
  if (k === "tone") return { state: "cond", dir: 1, lead: "Hawkish:" };
  const inv = e.inv ? -1 : 1;
  const a = aVal(e), f = fVal(e), p = pVal(e);
  if (a[0] != null) {
    let d = e.bw === 1 ? 1 : e.bw === 2 ? -1 : null;
    const vs = f[0] != null ? f : p;
    if (d == null) { const c = cmp(a, vs); d = c == null ? null : c * inv; }
    if (d == null) return null;
    return { state: "done", dir: d, why: d === 0 ? "in line" : `${d > 0 ? "better" : "worse"} than ${f[0] != null ? "forecast" : "previous"}` };
  }
  const c = cmp(f, p);
  if (c === 1 || c === -1) return { state: "fcst", dir: c * inv, why: `forecast ${c > 0 ? "above" : "below"} previous` };
  if (c === 0) return { state: "cond", dir: 1, lead: "Beat:", why: "forecast = previous" };
  if (e.importance < 2) return null;              // low impact and no forecast: nothing worth calling
  if (p[0] != null) return { state: "cond", dir: 1, lead: `${inv < 0 ? "Below" : "Above"} ${cellP(e).replace(/\s*\(rev.*$/, "")}:` };
  return { state: "cond", dir: 1, lead: inv < 0 ? "Lower:" : "Higher:" };
}
const arrow = (d) => (d > 0 ? "▲" : d < 0 ? "▼" : "•");
function fxCell(e) {
  const x = fxInfo(e);
  if (!x) return `<span class="fx-none">—</span>`;
  if (x.state === "none") return `<span class="fx-none">${esc(x.text)}</span>`;
  const cur = e.currency || "";
  const [pair, sgn] = cur === "USD" ? ["USD", 1] : PAIR[cur] || [cur, 1];
  const pd = x.dir * sgn, g = cur === "USD" ? -x.dir : 0;
  const cls = (d) => (d > 0 ? "up" : d < 0 ? "dn" : "flat");
  const word = (d) => (d > 0 ? "up" : d < 0 ? "down" : "flat");
  const pairTxt = pair === cur ? `${cur} ${word(x.dir)}` : `${cur} ${word(x.dir)} = ${pair} ${word(pd)}`;
  const goldTxt = cur === "USD" ? `gold ${word(g)}` : "gold barely moves (it follows US data)";
  const better = e.inv ? "lower" : "higher";
  const tip = x.state === "done" ? `Printed ${x.why}: ${pairTxt}, ${goldTxt}.`
    : x.state === "fcst" ? `${x.why[0].toUpperCase() + x.why.slice(1)} (${cellF(e)} vs ${cellP(e)}). If it prints at the forecast: ${pairTxt}, ${goldTxt}. `
      + `A forecast is partly priced in already; the bigger move comes from a beat or miss (${better} than forecast = ${cur} up${e.inv ? ", lower is better here" : ""}).`
    : x.lead === "Hawkish:" ? `Hawkish words (worried about inflation, open to hikes): ${pairTxt}, ${goldTxt}. Dovish: the reverse.`
      : `${x.lead.replace(/:$/, "")}${x.why ? ` (${x.why})` : ""}: ${pairTxt}, ${goldTxt}. The opposite does the reverse.`;
  const chips = `<span class="fx-chip ${cls(pd)}">${esc(pair)} ${arrow(pd)}</span>`
    + `<span class="fx-chip gold ${cls(g)}">Gold ${g ? arrow(g) : "~"}</span>`;
  return `<span class="fx fx-${x.state}" title="${esc(tip)}">${x.lead ? `<span class="fx-lead">${esc(x.lead)}</span>` : ""}`
    + `${x.state === "done" ? `<span class="fx-lead">Printed:</span>` : ""}${chips}`
    + `${x.state === "fcst" || x.state === "done" ? `<span class="fx-why">${esc(x.why)}</span>` : ""}</span>`;
}

// ---- "After release": how far price moved, the RR of trading the call, and was it tradable ----------
// One instrument per event: gold for US news, the currency's USD pair for the rest (backend/newsmove.py,
// this desk's own MT5 1-minute bars). The call is what the actual said (the "Printed" arrows): entry one
// minute after the print, best move vs the worst move against before it, over the next hour.
const MOVE_CURS = new Set(["USD", ...Object.keys(PAIR)]);
function wantMoves(e, now) {
  return e.ts < now - 60 && e.ts > now - 25 * 86400 && e.importance >= 2 && MOVE_CURS.has(e.currency)
    && !(moves.get(String(e.id))?.move?.complete);
}
async function fetchMoves() {
  const now = Date.now() / 1000;
  // high impact first, newest first; in batches so a busy week fills in progressively
  const want = events.filter((e) => wantMoves(e, now)).sort((a, b) => b.importance - a.importance || b.ts - a.ts);
  for (let i = 0; i < want.length && i < 240; i += 40) {
    try {
      const r = await api.econMoves(want.slice(i, i + 40).map((e) => ({ id: String(e.id), ts: e.ts, currency: e.currency })));
      for (const [id, v] of Object.entries(r.moves || {})) moves.set(id, v);
      if (!viewEl) return;
      draw();
    } catch { return; /* desk offline: the column stays empty */ }
  }
}
function mvCell(e) {
  const now = Date.now() / 1000;
  const covered = e.importance >= 2 && MOVE_CURS.has(e.currency);
  if (e.ts >= now) return covered ? `<span class="fx-none">after the release</span>` : "";
  const got = moves.get(String(e.id));
  if (!got) return covered && e.ts > now - 25 * 86400 ? `<span class="fx-none">…</span>` : "";
  const m = got.move || {};
  if (m.error) return `<span class="fx-none" title="${esc(m.error)}">no price data</span>`;
  const gold = got.name === "XAUUSD", pip = m.pip || 1;
  const label = gold ? "Gold" : got.name;
  const amt = (v) => (gold ? `$${Math.abs(v).toFixed(2)}` : `${(Math.abs(v) / pip).toFixed(1)}p`);
  const lvl = (v) => (gold ? v.toFixed(2) : v.toFixed(pip === 0.01 ? 3 : 5));
  const sgn = (v) => (v > 0 ? "▲" : v < 0 ? "▼" : "•");
  const head = m.moves["15"] ?? m.moves["5"] ?? m.moves["1"] ?? 0;
  const headK = m.moves["15"] != null ? "15m" : m.moves["5"] != null ? "5m" : "1m";
  // the call from the printed number, in this instrument's direction
  const x = fxInfo(e);
  let call = 0;
  if (x && x.state === "done" && x.dir) call = gold ? -x.dir : x.dir * (PAIR[e.currency] || [0, 1])[1];
  let verdict = "", rrTxt = "", why = "";
  if (call && m.up && m.down) {
    const ex = call > 0 ? m.up : m.down, other = call > 0 ? m.down : m.up;
    rrTxt = `RR ${ex.rr >= 10 ? "10+" : ex.rr.toFixed(1)}${ex.best_min ? ` <small>best at ${ex.best_min}m</small>` : ""}`;
    if (other.mfe >= m.min_move && other.mfe > ex.mfe * 1.5) verdict = `<span class="mv-v bad">✗ went against</span>`;
    else if (ex.mfe < m.min_move) verdict = `<span class="mv-v meh">small move</span>`;
    else if (ex.rr >= 2 && other.mfe >= m.min_move && other.mfe >= ex.mfe * 0.8)
      verdict = `<span class="mv-v ok" title="It paid quickly, then moved just as far the other way: take profit early">✓ quick, then reversed</span>`;
    else if (ex.rr >= 2) verdict = `<span class="mv-v ok">✓ tradable</span>`;
    else verdict = `<span class="mv-v bad">✗ choppy</span>`;
    why = ` Trading the call (${call > 0 ? "BUY" : "SELL"}) from ${lvl(m.entry)}, one minute after the print: best ${amt(ex.mfe)} `
      + `in your favour${ex.best_min ? ` (after ${ex.best_min} min)` : ""}, with ${amt(ex.mae)} against you before that → RR ${ex.rr}.`
      + ` The other way: best ${amt(other.mfe)}.`;
  } else {
    verdict = `<span class="mv-v meh">${x && x.state === "done" && x.dir === 0 ? "in line, no call" : "no call"}</span>`;
  }
  const steps = ["1", "5", "15", "60"].filter((k) => m.moves[k] != null)
    .map((k) => `${k}m ${sgn(m.moves[k])}${amt(m.moves[k])}`).join(", ");
  const tip = `${label} just before the release: ${lvl(m.before)}. After: ${steps}. Hour's range ${lvl(m.low)} – ${lvl(m.high)}.`
    + why + (m.complete ? "" : " (the hour is not over yet)")
    + " Hindsight on real 1-minute bars: news spreads widen and fills slip, which this does not include.";
  return `<span class="mv" title="${esc(tip)}"><span class="mv-chg ${head > 0 ? "up" : head < 0 ? "dn" : ""}">${esc(label)} ${sgn(head)} ${amt(head)}`
    + `<small>${headK}</small></span>${rrTxt ? `<span class="mv-rr">${rrTxt}</span>` : ""}${verdict}</span>`;
}

function countdown(sec) {
  if (sec < 60) return "in <1m";
  const m = Math.floor(sec / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  if (d) return `in ${d}d ${h % 24}h`;
  return h ? `in ${h}h ${m % 60}m` : `in ${m}m`;
}

function filtered() {
  const needle = q.trim().toLowerCase();
  const imps = IMP_OPTS[imp] || IMP_OPTS.all;
  return events.filter((e) => imps.includes(e.importance) && (!curs.size || curs.has(e.currency))
    && (cat === "all" || catOf(e) === cat)
    && (!needle || (e.title || "").toLowerCase().includes(needle) || (e.currency || "").toLowerCase().includes(needle)
        || regionName(e.country).toLowerCase().includes(needle)));
}

const impBars = (n) => `<span class="ec-imp i${n}" title="${["", "Low", "Medium", "High"][n]} importance"><i></i><i></i><i></i></span>`;

// ---- drop-down detail panel ----------------------------------------------------
function chartSvg(rels) {
  const pts = rels.filter((r) => r.actual != null);
  const due = rels.find((r) => r.actual == null && r.ts > Date.now() / 1000 - 3600);
  const dueVal = due ? (due.forecast ?? due.previous) : null;
  const all = [...pts.map((r) => r.actual), ...(dueVal != null ? [dueVal] : [])];
  if (pts.length < 2) return `<div class="empty-note">Not enough history to chart.</div>`;
  const W = 460, H = 170, L = 8, R = 40, T = 22, B = 26;
  const n = pts.length + (dueVal != null ? 1 : 0);
  const lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo || Math.abs(hi) || 1) * 0.15;
  const y = (v) => T + (H - T - B) * (1 - (v - (lo - pad)) / ((hi + pad) - (lo - pad)));
  const x = (i) => L + (W - L - R) * (n === 1 ? 0.5 : i / (n - 1));
  const u = pts[0];
  const lab = (v) => fmtVal(v, u.unit, u.scale);
  const mon = (ts) => new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", timeZone: tz });
  // label only the ends and the extremes - never every point
  const iMax = pts.reduce((b, r, i) => (r.actual > pts[b].actual ? i : b), 0);
  const iMin = pts.reduce((b, r, i) => (r.actual < pts[b].actual ? i : b), 0);
  const labelled = new Set([0, pts.length - 1, iMax, iMin]);
  const path = pts.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(r.actual).toFixed(1)}`).join(" ");
  let s = `<svg class="ec-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Recent releases">`;
  for (const f of [0.25, 0.5, 0.75]) s += `<line x1="${L}" x2="${W - R}" y1="${T + (H - T - B) * f}" y2="${T + (H - T - B) * f}" class="ec-grid"/>`;
  s += `<path d="${path}" class="ec-line"/>`;
  if (dueVal != null) {
    const xi = x(pts.length), yi = y(dueVal);
    s += `<path d="M${x(pts.length - 1)},${y(pts[pts.length - 1].actual)} L${xi},${yi}" class="ec-line due"/>`;
    s += `<circle cx="${xi}" cy="${yi}" r="4" class="ec-pt due"/><text x="${xi}" y="${yi - 9}" class="ec-lab" text-anchor="middle">due</text>`;
  }
  pts.forEach((r, i) => {
    const cx = x(i), cy = y(r.actual);
    s += `<circle cx="${cx}" cy="${cy}" r="4" class="ec-pt"/>`;
    if (labelled.has(i)) s += `<text x="${cx}" y="${cy - 9}" class="ec-lab" text-anchor="middle">${esc(lab(r.actual))}</text>`;
    s += `<circle cx="${cx}" cy="${cy}" r="11" class="ec-hit" data-tip="${esc(`${r.period || mon(r.ts)}: ${lab(r.actual)}${r.forecast != null ? " · forecast " + lab(r.forecast) : ""}`)}"/>`;
  });
  const step = Math.max(1, Math.ceil(n / 9));
  [...pts, ...(dueVal != null ? [due] : [])].forEach((r, i) => {
    if (i % step === 0 || i === n - 1) s += `<text x="${x(i)}" y="${H - 6}" class="ec-axis" text-anchor="middle">${esc(mon(r.ts))}</text>`;
  });
  return `<div class="ec-chartbox">${s}</svg><div class="ec-tip" hidden></div></div>`;
}

function detailHtml(e) {
  const d = details.get(e.id);
  const impName = ["", "Low", "Medium", "High"][e.importance];
  const head = `<div class="ecd-head">${flag(e.country)} <b>${esc(e.title)}</b>
    <span class="ecd-tag">${esc(regionName(e.country) || e.currency || "")}</span>
    ${e.currency ? `<span class="ecd-tag">${esc(e.currency)}</span>` : ""}
    <span class="ecd-tag imp${e.importance}">${impName} impact</span>
    ${e.period ? `<span class="ecd-tag">Covers ${esc(e.period.replace(/\.\s*/, " "))}</span>` : ""}
    <span class="hn-spacer"></span><button type="button" class="ecd-x" data-close="1" aria-label="Close">✕</button></div>`;
  if (!d || d === "loading") return `<div class="ecd">${head}<div class="empty-note">Loading recent releases…</div></div>`;
  if (d.error) return `<div class="ecd">${head}<div class="empty-note">${esc(d.error)}</div></div>`;
  const rels = d.releases || [];
  const nextTxt = d.next_ts ? new Date(d.next_ts * 1000).toLocaleString("en-US", { timeZone: tz, month: "short",
    day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : "Not on the schedule yet";
  const srcLink = e.source_url ? `<a href="${esc(e.source_url)}" target="_blank" rel="noopener noreferrer">${esc(e.source || "Source")} ↗</a>`
    : esc(e.source || "—");
  const table = rels.slice().reverse().slice(0, 6).map((r) => {
    const cmp = r.forecast ?? r.previous;
    const cls = r.actual == null || cmp == null || r.actual === cmp ? "" : (r.actual > cmp) !== !!d.inverted ? "pos" : "neg";
    return `<tr class="${String(r.id) === String(e.id) ? "cur" : ""}"><td><b>${esc(r.period || "")}</b><div class="mut">${tzDay(r.ts, tz)}</div></td>
      <td class="num ${cls}">${fmtVal(r.actual, r.unit, r.scale)}</td><td class="num">${fmtVal(r.forecast, r.unit, r.scale)}</td>
      <td class="num">${fmtVal(r.previous, r.unit, r.scale)}</td></tr>`;
  }).join("");
  return `<div class="ecd">${head}
    <div class="ecd-cols">
      <div class="ecd-text">
        <div class="ecd-h">What it is</div><p class="ecd-what">${esc(d.what || "—")}</p>
        <div class="ecd-h">Why it matters</div><p>${esc(d.why || "—")}</p>
        <div class="ecd-h">How to read it</div><p>${esc(d.how || "—")}</p>
        <div class="ecd-meta">
          <div><span class="mut">Source</span>${srcLink}</div>
          <div><span class="mut">Released</span>${esc(d.cadence || "—")}</div>
          <div><span class="mut">Next release</span>${esc(nextTxt)}</div>
        </div>
      </div>
      <div class="ecd-hist">
        <div class="ecd-h">Recent releases</div>
        ${rels.length ? chartSvg(rels) : `<div class="empty-note">No history for this event.</div>`}
        ${rels.length ? `<table class="ecd-table"><thead><tr><th>Release</th><th class="num">Actual</th><th class="num">Forecast</th><th class="num">Previous</th></tr></thead>
          <tbody>${table}</tbody></table>` : ""}
      </div>
    </div></div>`;
}

async function openDetail(e) {
  const have = details.get(e.id);
  if (have && have !== "loading" && !have.error) return;
  details.set(e.id, "loading");
  try {
    details.set(e.id, await api.econDetail(e));
  } catch (x) {
    details.set(e.id, { error: `Couldn't load the history: ${x.message}` });
  }
  if (openId === String(e.id)) draw();
}

// ---- table ---------------------------------------------------------------------
// an event's calendar day in the chosen timezone, remembered on the event (a long range is ~12k of them)
const dayOf = (e) => (e._dz === tz ? e._d : (e._dz = tz, e._d = tzDay(e.ts, tz)));
function rowsHtml(list) {
  if (err) return `<tr><td colspan="9" class="empty-note">${esc(err)}</td></tr>`;
  if (!list.length) {
    const [f0, t0] = span(), nd = Math.round((Date.parse(t0) - Date.parse(f0)) / 86400000) + 1;
    return `<tr><td colspan="9" class="empty-note">${events.length ? "No events match the filters."
      : `Loading events…${nd > 45 ? ` (${nd} days, this takes a few seconds)` : ""}`}</td></tr>`;
  }
  const now = Date.now() / 1000;
  const today = tzDay(now, tz);
  const nextId = (list.slice().sort((a, b) => a.ts - b.ts).find((e) => e.ts >= now) || {}).id;
  const days = new Map();
  for (const e of list) { const d = dayOf(e); if (!days.has(d)) days.set(d, []); days.get(d).push(e); }
  for (const [d, evs] of days) {     // upcoming first (soonest on top), then what already printed (newest first)
    const up = evs.filter((e) => e.ts >= now).sort((a, b) => a.ts - b.ts);
    const past = evs.filter((e) => e.ts < now).sort((a, b) => b.ts - a.ts);
    days.set(d, [...up, ...past]);
  }
  let html = "", n = 0;
  for (const [d, evs] of days) {
    if (n >= shown) break;
    html += `<tr class="ec-dayrow"><td colspan="9"><b>${dayTitle(d)}</b>${d === today ? `<span class="hn-today">Today</span>` : ""}
      <span class="mut">${evs.length} events</span></td></tr>`;
    for (const e of evs.slice(0, shown - n)) {
      n++;
      const upcoming = e.ts >= now;
      const when = upcoming && mode === "countdown" && e.ts - now < 86400 ? countdown(e.ts - now) : tzTime(e.ts, tz, false);
      const cmp = e.forecast ?? e.previous;
      const cls = e.bw === 1 ? "pos" : e.bw === 2 ? "neg"
        : e.actual == null || cmp == null || e.actual === cmp ? "" : (e.actual > cmp) !== !!e.inv ? "pos" : "neg";
      const per = e.period_short ? ` (${esc(e.period_short)})` : "";
      const open = openId === String(e.id);
      html += `<tr class="ec-row${upcoming ? " up" : ""}${e.id === nextId ? " next" : ""}${open ? " open" : ""}" data-ev="${esc(e.id)}">
        <td class="ec-when${upcoming && mode === "countdown" ? " cd" : ""}">${when}</td>
        <td class="ec-curc"><span class="ec-cur">${flag(e.country)} ${esc(e.currency || e.country || "")}</span></td>
        <td class="ec-title">${esc(e.title)}${per}<span class="ec-caret">${open ? "▴" : "▾"}</span></td>
        <td class="ec-fxc" data-l="If forecast is right">${fxCell(e)}</td>
        <td class="ec-mvc" data-l="After release">${mvCell(e)}</td>
        <td class="ec-impc">${impBars(e.importance)}</td>
        <td class="num ec-a ${cls}" data-l="Actual"><b>${cellA(e)}</b></td>
        <td class="num ec-f" data-l="Forecast">${cellF(e)}</td>
        <td class="num ec-p" data-l="Previous">${cellP(e)}</td></tr>`;
      if (open) html += `<tr class="ec-detail"><td colspan="9">${detailHtml(e)}</td></tr>`;
    }
  }
  if (list.length > n) {
    html += `<tr class="ec-more"><td colspan="9"><button type="button" class="btn sm ghost" data-more="1">Show ${Math.min(PAGE, list.length - n).toLocaleString()} more</button>
      <span class="mut">${(list.length - n).toLocaleString()} more in this range · the filters narrow it down</span></td></tr>`;
  }
  return html;
}

function filtersHtml() {
  if (!showFilters) return "";
  const all = [...new Set([...MAJORS, ...events.map((e) => e.currency).filter(Boolean)])].sort();
  const label = curs.size ? `Countries (${curs.size})` : "All countries";
  return `<div class="ec-filters">
    <div class="ec-f"><span class="ec-fl">Country</span>
      <button type="button" class="ec-dd" data-curdd="1">${esc(label)} <span>▾</span></button>
      ${curOpen ? `<div class="ec-pop">
        <div class="ec-pop-acts"><button type="button" class="hn-chip" data-cur="*">All</button>
          <button type="button" class="hn-chip" data-cur="majors">Majors</button></div>
        ${all.map((c) => {
          const cc = (events.find((e) => e.currency === c) || {}).country;
          return `<label class="ec-opt"><input type="checkbox" data-curcb="${esc(c)}" ${curs.has(c) ? "checked" : ""}> ${flag(cc)} ${esc(c)} <span class="mut">${esc(regionName(cc) || "")}</span></label>`;
        }).join("")}</div>` : ""}</div>
    <div class="ec-f"><span class="ec-fl">Category</span>
      <select class="ec-sel" data-cat="1"><option value="all">All Categories</option>
        ${Object.entries(CATS).map(([k, v]) => `<option value="${k}" ${cat === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
    <div class="ec-f"><span class="ec-fl">Importance</span>
      <select class="ec-sel" data-impsel="1">${Object.entries(IMP_LABEL).map(([k, v]) => `<option value="${k}" ${imp === k ? "selected" : ""}>${v}</option>`).join("")}</select></div>
  </div>`;
}

function draw() {
  if (!viewEl) return;
  const [from, to] = span();
  const sig = [range, from, to, imp, cat, [...curs].sort().join(), q].join("|");
  if (sig !== shownSig) { shown = PAGE; shownSig = sig; }   // a new range or filter starts from the first page
  const now = Date.now() / 1000;
  const qEl = viewEl.querySelector(".ec-q");
  const focus = qEl && document.activeElement === qEl;
  const caret = focus ? qEl.selectionStart : null;
  const scrollY = window.scrollY;
  const list = filtered();
  const active = curs.size || cat !== "all" || imp !== "all" || q;
  const upd = updatedAt ? Math.round((Date.now() - updatedAt) / 60000) : null;
  viewEl.innerHTML = `<div class="card ec-card">
    <div class="ec-top">
      <div class="ec-ranges">${RANGES.map((r) => `<button type="button" class="${r === range ? "on" : ""}" data-range="${r}">${r === "Custom dates" ? "📅 " : ""}${r}</button>`).join("")}</div>
      ${range === "Custom dates" ? `<span class="ec-custom"><input type="date" data-cfrom value="${from}"> → <input type="date" data-cto value="${to}"></span>` : ""}
      <span class="hn-spacer"></span>
      <button type="button" class="ec-fbtn${active ? " on" : ""}" data-filters="1">${active ? "● " : ""}${showFilters ? "Hide Filters ▴" : "Show Filters ▾"}</button>
    </div>
    ${filtersHtml()}
    <div class="ec-top">
      <span class="ec-now">🕑 Current time <b id="ec-clock">${tzTime(now, tz, false)}</b> <span class="mut">(${tzLabel(tz)})</span></span>
      <select class="hn-tz" data-tz="1">${tzSelect(tz)}</select>
      <span class="ec-mode"><button type="button" class="${mode === "clock" ? "on" : ""}" data-mode="clock">Clock</button><button type="button" class="${mode === "countdown" ? "on" : ""}" data-mode="countdown">Countdown</button></span>
      <span class="hn-spacer"></span>
      <input class="hn-q ec-q" type="search" placeholder="Find an event…" value="${esc(q)}">
      <span class="ec-count">Showing <b>${list.length}</b> of ${events.length}</span>
      <button type="button" class="btn sm ghost" data-reset="1">Reset</button>
    </div>
    <div class="table-wrap"><table class="ec-table">
      <thead><tr><th style="width:96px">Time</th><th style="width:90px">Cur.</th><th>Event</th><th class="ec-fxh" style="width:310px" title="Which way the currency pair and gold go if the release comes out as forecast (forecast vs previous). Once the number is out: what the actual did. Gold is only called on US data.">If forecast is right <span class="mut">ⓘ</span></th><th class="ec-mvh" style="width:270px" title="How far the price moved after the number came out: gold for US news, the forex pair for other countries. RR = best move in the direction of the call ÷ the worst move against you before it, entering one minute after the print, over the next hour.">After release <span class="mut">ⓘ</span></th><th style="width:56px">Imp.</th>
        <th class="num" style="width:110px">Actual</th><th class="num" style="width:110px">Forecast</th><th class="num" style="width:130px">Previous</th></tr></thead>
      <tbody>${rowsHtml(list)}</tbody></table></div>
    <div class="ec-foot"><span>Source: TradingView + ForexFactory · ${upd == null ? "loading" : upd < 1 ? "Updated just now" : `Updated ${upd} min ago`}</span>
      <span>Times in ${esc(tz.replace(/_/g, " "))} · ${list.length} events</span></div>
  </div>`;
  if (focus) { const n = viewEl.querySelector(".ec-q"); n.focus(); n.setSelectionRange(caret, caret); }
  window.scrollTo(0, scrollY);
}

async function load() {
  const [from, to] = span();
  const a = tzMidnight(from, tz), b = tzMidnight(addDays(to, 1), tz);
  try {
    const r = await api.econcal(a, b);
    if (!viewEl) return;
    events = (r.events || []).filter((e) => e.ts >= a && e.ts < b);
    err = null;
    updatedAt = Date.now();
    fetchMoves();
  } catch (e) {
    err = `Couldn't load the calendar: ${e.message}`;
  }
  draw();
}

function reload() { events = []; openId = null; draw(); load(); }

// The minute timer: a range that is all in the past is final, and a long custom pick is several MB,
// so those are not refetched every minute (long ones that reach today: every 10 minutes).
function refresh() {
  const [from, to] = span();
  const a = tzMidnight(from, tz), b = tzMidnight(addDays(to, 1), tz);
  if (events.length && b < Date.now() / 1000 - 3600) return;
  if (b - a > 45 * 86400 && updatedAt && Date.now() - updatedAt < 10 * 60000) return;
  load();
}

function bind(el) {
  el.addEventListener("click", (e) => {
    const t = e.target.closest("[data-range],[data-mode],[data-filters],[data-cur],[data-curdd],[data-reset],[data-close],[data-ev],[data-more]");
    if (!t) {
      if (curOpen && !e.target.closest(".ec-pop")) { curOpen = false; draw(); }
      return;
    }
    if (t.dataset.range) { range = t.dataset.range; lsSet("vd.ec.range", range); reload(); return; }
    if (t.dataset.more) shown += PAGE;
    else if (t.dataset.mode) { mode = t.dataset.mode; lsSet("vd.ec.mode", mode); }
    else if (t.dataset.filters) { showFilters = !showFilters; curOpen = false; lsSet("vd.ec.showf", showFilters); }
    else if (t.dataset.curdd) curOpen = !curOpen;
    else if (t.dataset.cur) {
      curs = t.dataset.cur === "majors" ? new Set(MAJORS) : new Set();
      lsSet("vd.ec.curs", [...curs]);
    } else if (t.dataset.reset) {
      curs = new Set(); cat = "all"; imp = "all"; q = ""; curOpen = false;
      lsSet("vd.ec.curs", []); lsSet("vd.ec.cat", cat); lsSet("vd.ec.imp", imp);
    } else if (t.dataset.close) openId = null;
    else if (t.dataset.ev) {
      if (e.target.closest("a")) return;
      const ev = events.find((x) => String(x.id) === t.dataset.ev);
      openId = openId === t.dataset.ev ? null : t.dataset.ev;
      if (openId && ev) openDetail(ev);
    }
    draw();
  });
  el.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches("[data-tz]")) { tz = t.value; lsSet("vd.ec.tz2", tz); reload(); }
    else if (t.matches("[data-curcb]")) {
      if (t.checked) curs.add(t.dataset.curcb); else curs.delete(t.dataset.curcb);
      lsSet("vd.ec.curs", [...curs]); draw();
    } else if (t.matches("[data-cat]")) { cat = t.value; lsSet("vd.ec.cat", cat); draw(); }
    else if (t.matches("[data-impsel]")) { imp = t.value; lsSet("vd.ec.imp", imp); draw(); }
    else if (t.matches("[data-cfrom],[data-cto]")) {
      const [f, to] = span();
      custom = { from: t.matches("[data-cfrom]") ? t.value || f : f, to: t.matches("[data-cto]") ? t.value || to : to };
      lsSet("vd.ec.custom", custom); reload();
    }
  });
  el.addEventListener("input", (e) => { if (e.target.matches(".ec-q")) { q = e.target.value; draw(); } });
  // clicking anywhere outside the country list closes it
  document.addEventListener("click", (e) => {
    if (curOpen && viewEl && !e.target.closest(".ec-pop,[data-curdd]")) { curOpen = false; draw(); }
  });
  // chart tooltip: hover a point
  el.addEventListener("mouseover", (e) => {
    const box = e.target.closest(".ec-chartbox");
    if (!box) return;
    const tip = box.querySelector(".ec-tip");
    const h = e.target.closest(".ec-hit");
    if (!h) { tip.hidden = true; return; }
    const b = box.getBoundingClientRect(), r = h.getBoundingClientRect();
    tip.textContent = h.dataset.tip;
    tip.hidden = false;
    tip.style.left = `${r.left - b.left + r.width / 2}px`;
    tip.style.top = `${r.top - b.top}px`;
  });
}

export async function render(el) {
  teardown();
  viewEl = el;
  if (!el.dataset.ecBound) { bind(el); el.dataset.ecBound = "1"; }
  draw();
  await load();
  timer = setInterval(refresh, 60000);
  tick = setInterval(() => {
    if (!viewEl) return;
    const c = viewEl.querySelector("#ec-clock");
    if (c) c.textContent = tzTime(Date.now() / 1000, tz, false);
    const typing = document.activeElement?.classList?.contains("ec-q");
    const hovering = viewEl.querySelector(".ecd:hover, .ec-pop:hover, select:focus");
    if (mode === "countdown" && new Date().getSeconds() === 0 && !typing && !curOpen && !hovering) draw();
  }, 1000);
}

export function teardown() {
  clearInterval(timer); clearInterval(tick); timer = tick = null; viewEl = null;
}
