// US Treasury: the daily yield curve and the auction calendar, day by day.
import { $, $$, num, esc, fmtDur } from "../util.js";
import { api } from "../api.js";

let data = null;
let at = 0;
let tick = null;

function bp(v) {
  if (v === null || v === undefined) return `<span class="mut">—</span>`;
  const cls = v > 0 ? "neg" : v < 0 ? "pos" : "mut";   // yields up = gold down
  return `<span class="${cls}">${v > 0 ? "+" : ""}${num(v, 1)}bp</span>`;
}

function curveCard(c) {
  if (!c) return `<div class="card"><div class="empty-note">yield curve unavailable</div></div>`;
  const key = c.tenors.find((t) => t.tenor === "10 Yr");
  const s = c.spreads;
  return `<div class="card">
    <div class="card-title">Yield curve — ${esc(c.date)}
      <span class="mut" style="text-transform:none;letter-spacing:0">
        vs ${esc(c.prev_date || "prior")}</span></div>
    <div class="bond-hero">
      <div>
        <div class="bh-label">US 10-YEAR</div>
        <div class="bond-big">${key ? num(key.yield, 2) : "—"}<small>%</small></div>
        <div class="stat-sub">${key ? bp(key.change_bp) : ""} on the day</div>
      </div>
      <div class="bond-spreads">
        <div><span class="fact-k">2s10s</span> <b class="${s["2s10s"] < 0 ? "neg" : ""}">${num(s["2s10s"], 0)}bp</b></div>
        <div><span class="fact-k">3m10y</span> <b class="${s["3m10y"] < 0 ? "neg" : ""}">${num(s["3m10y"], 0)}bp</b></div>
        <div><span class="fact-k">5s30s</span> <b>${num(s["5s30s"], 0)}bp</b></div>
      </div>
    </div>
    ${c.inverted ? `<div class="banner warning"><div class="banner-body">
      Curve is <b>inverted</b> (2s10s negative) — short rates above long.</div></div>` : ""}
    <div class="curve-grid">${c.tenors.map((t) => `
      <div class="curve-cell">
        <div class="cc-tenor">${esc(t.tenor)}</div>
        <div class="cc-yield">${num(t.yield, 2)}%</div>
        <div class="cc-chg">${bp(t.change_bp)}</div>
      </div>`).join("")}</div>
  </div>`;
}

function dayBlock(d) {
  const cls = d.delta_days === 0 ? "today" : d.delta_days < 0 ? "past" : "";
  return `<div class="bond-day ${cls}">
    <div class="bd-head">${esc(d.label)}</div>
    ${d.events.map((e) => `
      <div class="bd-row ${e.released ? "done" : ""}">
        <span class="bd-time">${esc(e.time)}</span>
        <span class="bd-title">${esc(e.title)}</span>
        <span class="bd-vals">
          ${e.actual !== null && e.actual !== undefined
            ? `<b>${esc(String(e.actual))}%</b>` : ""}
          ${e.previous !== null && e.previous !== undefined
            ? `<span class="mut">prev ${esc(String(e.previous))}%</span>` : ""}
          ${!e.released && e.in_sec > 0
            ? `<span class="js-cd mut" data-ts="${e.ts}">${fmtDur(e.in_sec)}</span>` : ""}
        </span>
      </div>`).join("")}
  </div>`;
}

export async function render(el) {
  const now = Date.now() / 1000;
  if (!data || now - at > 300) {
    at = now;
    try {
      data = await api.bonds();
    } catch (e) {
      el.innerHTML = `<div class="banner danger"><div class="banner-body">${esc(e.message)}</div></div>`;
      return;
    }
  }
  const upcoming = data.days.filter((d) => d.delta_days >= 0);
  const past = data.days.filter((d) => d.delta_days < 0).slice(-3);

  el.innerHTML = `
  ${data.errors?.length ? `<div class="banner warning"><div class="banner-body">
    ${esc(data.errors.join(" · "))} — showing the last cached copy.</div></div>` : ""}
  ${data.curve_stale ? `<div class="banner warning"><div class="banner-body">
    Yield curve is more than 6h old. Treasury publishes once per business day,
    so this is normal at weekends.</div></div>` : ""}

  <div class="two-col">
    ${curveCard(data.curve)}
    <div class="card">
      <div class="card-title">Next Treasury event</div>
      ${data.next ? `
        <div class="bond-big" style="font-size:22px">${esc(data.next.title)}</div>
        <div class="news-cd js-cd" data-ts="${data.next.ts}">${fmtDur(data.next.in_sec)}</div>
        <div class="stat-sub">${data.next.previous !== null && data.next.previous !== undefined
          ? `previous ${esc(String(data.next.previous))}%` : ""}</div>`
        : `<div class="empty-note">nothing scheduled</div>`}
      <div class="note" style="margin-top:12px">Yields drive gold. A strong
        auction pushes yields <b>down</b> (gold-positive, dollar-negative); a
        weak one pushes them <b>up</b>. Colours above follow that convention —
        rising yields show red.</div>
    </div>
  </div>

  <div class="card section-gap">
    <div class="card-title">Auction calendar — ${data.upcoming_count} upcoming</div>
    <div class="bond-days">${upcoming.map(dayBlock).join("")}</div>
  </div>

  ${past.length ? `<div class="card section-gap">
    <div class="card-title">Recently settled</div>
    <div class="bond-days">${past.map(dayBlock).join("")}</div>
  </div>` : ""}

  <div class="note section-gap">Curve from the <b>US Treasury</b> daily
    publication; auctions from the <b>TradingView</b> economic calendar.
    ForexFactory's free weekly feed carries no auctions at all, which is why
    they never appeared on the News page.</div>`;

  clearInterval(tick);
  tick = setInterval(() => {
    const t = Date.now() / 1000;
    $$(".js-cd", el).forEach((n) => {
      const ts = Number(n.dataset.ts);
      if (ts) n.textContent = ts > t ? fmtDur(ts - t) : "live";
    });
  }, 1000);
}

export function teardown() {
  clearInterval(tick);
  tick = null;
}
