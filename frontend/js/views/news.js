// Red-folder USD news. The releases that turn a 1% position into a 5% breach.
import { $, $$, esc, num, fmtDur, toast } from "../util.js";
import { api } from "../api.js";

let cache = null;
let at = 0;
let tick = null;

const FOLDER = { High: "🔴", Medium: "🟠", Low: "🟡", Holiday: "⚪" };


const ARROW = { up: "▲", down: "▼", flat: "=" };

function dirPill(label, dir) {
  if (!dir) return "";
  const cls = dir === "up" ? "pos" : dir === "down" ? "neg" : "mut";
  return `<span class="dir ${cls}"><span class="dir-k">${label}</span>${ARROW[dir] || ""}</span>`;
}

/** What the print MEANT (after) or what to watch for (before). */
function reactionCell(e) {
  if (e.reaction) {
    const r = e.reaction;
    return `<span class="react ${r.strength === "large" ? "strong" : ""}"
      title="${esc(r.note)}">${dirPill("USD", r.usd)}${dirPill("Gold", r.gold)}
      <span class="react-str">${esc(r.strength)}</span>
      ${r.inverted ? `<span class="inv-tag">inv</span>` : ""}</span>`;
  }
  if (e.expect) {
    const x = e.expect;
    return `<span class="react pending" title="${esc(x.note)}">
      <span class="mut">higher →</span>${dirPill("USD", x.higher.usd)}${dirPill("Gold", x.higher.gold)}
      ${x.polarity === "inverted" ? `<span class="inv-tag">inverted</span>` : ""}</span>`;
  }
  return `<span class="mut">—</span>`;
}

function sheetCard(sheet) {
  if (!sheet?.length) return "";
  return `<div class="card section-gap">
    <div class="card-title">Reaction guide — what each release does to USD &amp; gold</div>
    <div class="table-wrap"><table>
      <thead><tr><th>Release</th><th>Print</th><th>USD</th><th>Gold</th>
        <th>Print</th><th>USD</th><th>Gold</th></tr></thead>
      <tbody>${sheet.map((r) => {
        const lowUsd = r.high_usd === "up" ? "down" : "up";
        const lowGold = r.high_gold === "up" ? "down" : "up";
        return `<tr class="${r.inverted ? "tier1" : ""}">
          <td><b>${esc(r.event)}</b>${r.inverted
            ? ` <span class="inv-tag">INVERTED</span>` : ""}</td>
          <td class="mut">${esc(r.high)}</td>
          <td>${dirPill("", r.high_usd)}</td>
          <td>${dirPill("", r.high_gold)}</td>
          <td class="mut">${esc(r.low)}</td>
          <td>${dirPill("", lowUsd)}</td>
          <td>${dirPill("", lowGold)}</td>
        </tr>`;
      }).join("")}</tbody></table></div>
    <div class="note" style="margin-top:10px">The mechanism is the same in every
      row: anything that keeps the Fed hawkish lifts the dollar and real yields,
      and gold — which pays no yield — falls. <b>Unemployment is inverted</b>:
      a higher number is bad news, therefore dovish, therefore gold-positive.
      <br><br><b>Size matters more than direction.</b> This repo's own news-desk
      backtest found only LARGE surprises were tradeable — small beats and
      misses were indistinguishable from noise after costs.</div>
  </div>`;
}

function evTime(ts) {
  return new Date(ts * 1000).toLocaleString([], {
    weekday: "short", hour: "2-digit", minute: "2-digit",
  });
}

function evDay(ts) {
  return new Date(ts * 1000).toLocaleDateString([], {
    weekday: "long", month: "short", day: "numeric",
  });
}

function surpriseCell(e) {
  // A released event with no actual is a FEED gap, not a pending release —
  // showing the same "—" for both is what hid a 6.4-vs-6.2 GDP surprise.
  if (e.actual === null || e.actual === undefined) {
    return e.released
      ? `<td class="mut r" title="Released, but no matching value in the actuals feed yet">no value</td>`
      : `<td class="mut r">—</td>`;
  }
  const s = e.surprise;
  const cls = s === null || s === undefined ? "mut" : s > 0 ? "pos" : s < 0 ? "neg" : "mut";
  return `<td class="r"><b>${esc(e.actual)}</b>${
    s !== null && s !== undefined
      ? ` <span class="${cls}">(${s > 0 ? "+" : ""}${num(s, 2)})</span>` : ""}</td>`;
}

function upcomingTable(rows) {
  if (!rows?.length) {
    return `<div class="empty-note">No high-impact USD events scheduled in the next 7 days.</div>`;
  }
  let lastDay = "";
  const out = [];
  for (const e of rows) {
    const day = evDay(e.ts);
    if (day !== lastDay) {
      lastDay = day;
      out.push(`<tr class="day-sep"><td colspan="6">${esc(day)}</td></tr>`);
    }
    out.push(`<tr class="${e.tier1 ? "tier1" : ""}">
      <td class="mono">${esc(evTime(e.ts))}</td>
      <td>${FOLDER[e.impact] || "⚪"} <span class="mut">${esc(e.currency)}</span></td>
      <td><b>${esc(e.title)}</b>${e.tier1 ? ` <span class="tier-tag">TIER 1</span>` : ""}</td>
      <td class="r mut">${esc(e.forecast || "—")}</td>
      <td class="r mut">${esc(e.previous || "—")}</td>
      <td>${reactionCell(e)}</td>
      <td class="r"><span class="js-cd" data-ts="${e.ts}">${fmtDur(e.in_sec)}</span></td>
    </tr>`);
  }
  return `<div class="table-wrap"><table>
    <thead><tr><th>Time</th><th>Impact</th><th>Event</th>
      <th class="r">Forecast</th><th class="r">Previous</th>
      <th>If higher</th><th class="r">In</th></tr></thead>
    <tbody>${out.join("")}</tbody></table></div>`;
}

function recentTable(rows) {
  if (!rows?.length) return `<div class="empty-note">Nothing released in the last 48h.</div>`;
  return `<div class="table-wrap"><table>
    <thead><tr><th>Time</th><th>Event</th><th class="r">Actual</th>
      <th class="r">Forecast</th><th class="r">Previous</th>
      <th>Meant</th></tr></thead>
    <tbody>${rows.map((e) => `<tr>
      <td class="mono mut">${esc(evTime(e.ts))}</td>
      <td>${FOLDER[e.impact] || "⚪"} <b>${esc(e.title)}</b></td>
      ${surpriseCell(e)}
      <td class="r mut">${esc(e.forecast || "—")}</td>
      <td class="r mut">${esc(e.previous || "—")}</td>
      <td>${reactionCell(e)}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

export async function render(el, live) {
  const now = Date.now() / 1000;
  if (!cache || now - at > 20) {
    at = now;
    try {
      cache = await api.news();
    } catch (e) {
      el.innerHTML = `<div class="banner danger">News feed unavailable: ${esc(e.message)}</div>`;
      return;
    }
  }
  const n = cache;
  const b = n.blackout || { active: false };
  const nxt = n.next;

  el.innerHTML = `
  ${b.active ? `<div class="banner danger"><div class="banner-body">NEWS BLACKOUT — ${esc(b.event)}
    ${b.phase === "before"
      ? `releases in <b>${fmtDur(b.in_sec)}</b>`
      : `released <b>${fmtDur(-b.in_sec)}</b> ago`}.
    Window clears in <b>${fmtDur(b.until_sec)}</b>. Spreads widen and stops slip
    through the floor here — this is how daily loss limits get breached.</div></div>` : ""}

  <div class="three-col">
    <div class="card">
      <div class="card-title">Next high-impact USD release</div>
      ${nxt ? `
        <div class="big-num">${esc(nxt.title)}</div>
        <div class="news-cd js-cd" data-ts="${nxt.ts}">${fmtDur(nxt.in_sec)}</div>
        <div class="stat-sub">${esc(evDay(nxt.ts))} at ${esc(evTime(nxt.ts))} ·
          forecast ${esc(nxt.forecast || "—")} · previous ${esc(nxt.previous || "—")}</div>`
      : `<div class="empty-note">Nothing scheduled.</div>`}
    </div>
    <div class="card">
      <div class="card-title">Blackout window</div>
      <div class="field">
        <label>Minutes before</label>
        <input type="number" id="n-before" min="0" max="120" value="${n.blackout_before_min ?? 15}">
      </div>
      <div class="field">
        <label>Minutes after</label>
        <input type="number" id="n-after" min="0" max="120" value="${n.blackout_after_min ?? 15}">
      </div>
      <label class="chk"><input type="checkbox" id="n-block">
        <span>Block dashboard orders inside the window</span></label>
      <label class="chk"><input type="checkbox" id="n-nospeech">
        <span>Hide speeches (Fed members speaking, testimony)</span></label>
      <div class="field" style="margin-top:8px">
        <label>Minimum impact</label>
        <select id="n-impact">
          <option value="High">🔴 High only</option>
          <option value="Medium">🟠 Medium and above</option>
          <option value="Low">🟡 Everything</option>
        </select>
        <div class="hint">Tier-1 names show at Medium regardless</div>
      </div>
      <button class="btn primary" id="n-save" style="margin-top:10px">Save</button>
    </div>
    <div class="card">
      <div class="card-title">Feed</div>
      <div class="stat-sub">${esc(n.source || "")}</div>
      <div class="stat-sub" style="margin-top:8px">
        Calendar refreshed ${n.last_fetch
          ? `${fmtDur(now - n.last_fetch)} ago` : "never"}<br>
        Actuals refreshed ${n.last_actuals
          ? `${fmtDur(now - n.last_actuals)} ago` : "never"}
      </div>
      ${n.stale ? `<div class="banner warning" style="margin-top:10px">Calendar is
        stale — showing the last cached copy.</div>` : ""}
      ${n.error ? `<div class="banner warning" style="margin-top:10px">${esc(n.error)}</div>` : ""}
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title" style="display:flex;align-items:center;justify-content:space-between;gap:10px">
      <span>Released — last 48h</span>
      <button class="btn" id="n-refresh" title="Re-pull the calendar and actuals now">⟳ Refresh</button>
    </div>
    ${recentTable(n.recent)}
  </div>

  <div class="card section-gap">
    <div class="card-title">Upcoming — red folder &amp; tier-1 USD</div>
    ${upcomingTable(n.upcoming)}
  </div>

  ${sheetCard(n.sheet)}`;

  api.settings().then((s) => {
    const before = $("#n-before", el);
    if (!before) return;
    before.value = s.news.blackout_before_min;
    $("#n-after", el).value = s.news.blackout_after_min;
    $("#n-block", el).checked = !!s.news.block_trades_in_blackout;
    $("#n-nospeech", el).checked = s.news.exclude_speeches !== false;
    $("#n-impact", el).value = s.news.min_impact || "High";
  }).catch(() => {});

  const rf = $("#n-refresh", el);
  if (rf) {
    rf.onclick = async () => {
      rf.disabled = true;
      rf.textContent = "⟳ Refreshing…";
      try {
        const j = await api.newsRefresh();
        cache = j;
        at = Date.now() / 1000;
        toast(j.refreshed ? "News refreshed." : "Just refreshed — wait a few seconds.");
        render(el);
      } catch (e) {
        toast(e.message, "danger");
        rf.disabled = false;
        rf.textContent = "⟳ Refresh";
      }
    };
  }

  const save = $("#n-save", el);
  if (save) {
    save.onclick = async () => {
      try {
        await api.saveSettings({
          news: {
            blackout_before_min: Number($("#n-before", el).value) || 0,
            blackout_after_min: Number($("#n-after", el).value) || 0,
            block_trades_in_blackout: $("#n-block", el).checked,
            exclude_speeches: $("#n-nospeech", el).checked,
            min_impact: $("#n-impact", el).value,
          },
        });
        toast("News settings saved.");
        cache = null;
        at = 0;
        render(el);
      } catch (e) {
        toast(e.message, "danger");
      }
    };
  }

  startTick(el);
}

function startTick(el) {
  stopTick();
  tick = setInterval(() => {
    const now = Date.now() / 1000;
    $$(".js-cd", el).forEach((n) => {
      const ts = Number(n.dataset.ts);
      n.textContent = ts > now ? fmtDur(ts - now) : "released";
    });
  }, 1000);
}

function stopTick() {
  if (tick) clearInterval(tick);
  tick = null;
}

export function teardown() {
  stopTick();
}
