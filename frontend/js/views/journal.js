import { money, pnlClass, num, esc, sourceOf, closedBy } from "../util.js";
import { api } from "../api.js";

// R cell: real R colored by sign; synthetic (no-stop) R shown muted + italic + ~
function rrCell(val, synthetic) {
  if (val === null || val === undefined) return `<td class="mono mut">—</td>`;
  const txt = (val > 0 ? "+" : "") + val.toFixed(2) + "R";
  if (synthetic) {
    return `<td class="mono" style="color:var(--faint);font-style:italic"` +
      ` title="synthetic R — this trade had no stop, so it's measured against your max-loss-per-trade budget">~${txt}</td>`;
  }
  const cls = val > 0 ? "pos" : val < 0 ? "neg" : "mut";
  return `<td class="mono ${cls}">${txt}</td>`;
}


// Deal times are broker-stamped; subtract the broker offset so they read in the viewer's own timezone.
let offSec = 0;
const real = (t) => (t - offSec) * 1000;
const fmtT = (t) => new Date(real(t)).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const pipTxt = (v) => (v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + v);

// One <tr>. `kind`: "" plain trade, "grp" parent of partial exits, "kid" a partial exit.
function closeRow(c, kind, extra) {
  const src = sourceOf(c.magic);
  const cb = closedBy(c);
  const lead = kind === "kid" ? `<span class="branch">└</span>` : "";
  const sym = kind === "kid"
    ? `<span class="mut">partial exit</span>`
    : `<b>${esc(c.symbol)}</b>${extra || ""}${c.setup ? ` <span class="setup-chip" title="The bot's own setup name (its order comment)">${esc(c.setup)}</span>` : ""}`;
  return `<tr class="${kind ? kind + "-row" : ""}">
    <td class="mut">${lead}${fmtT(c.time)}</td>
    <td>${sym}</td>
    <td>${kind === "kid" ? "" : c.side ? `<span class="side-badge ${c.side}">${c.side}</span>` : ""}</td>
    <td class="mono">${num(c.volume)}</td>
    <td class="mono">${kind === "kid" ? "" : (c.entry_price ?? "—")}</td>
    <td class="mono">${c.price}</td>
    <td class="mono ${pnlClass(c.net_pips)}"><b>${pipTxt(c.net_pips)}</b></td>
    <td class="mono pos">${c.mfe_pips === null || c.mfe_pips === undefined ? "—" : "+" + c.mfe_pips}</td>
    <td class="mono ${c.mae_pips ? "neg" : "mut"}">${c.mae_pips === null || c.mae_pips === undefined ? "—" : (c.mae_pips > 0 ? "-" : "") + c.mae_pips}</td>
    ${rrCell(c.max_rr, c.rr_synthetic)}
    ${rrCell(c.min_rr, c.rr_synthetic)}
    <td class="mono ${c.mae_usd < -0.005 ? "neg" : "mut"}">${c.mae_usd === null || c.mae_usd === undefined ? "—" : money(c.mae_usd)}</td>
    <td class="mono ${pnlClass(c.pnl)}"><b>${money(c.pnl, { sign: true })}</b></td>
    <td><span class="src-badge ${cb.cls}" title="${esc(cb.tip)}">${esc(cb.label)}</span></td>
    <td>${kind === "kid" ? "" : `<span class="src-badge ${src.cls}">${esc(src.label)}</span>`}</td>
  </tr>`;
}

// Closes of one position (same position_id) are branched under a parent row
// that totals them; single-exit trades stay plain rows.
function tradeRows(closes) {
  const groups = new Map();
  for (const c of closes) {
    const k = c.position_id ?? `t${c.ticket}`;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(c);
  }
  const sum = (a, f) => a.reduce((s, x) => s + (f(x) || 0), 0);
  const vals = (a, f) => a.map(f).filter((v) => v !== null && v !== undefined);
  let html = "";
  for (const kids of groups.values()) {
    if (kids.length === 1) { html += closeRow(kids[0], ""); continue; }
    kids.sort((a, b) => b.time - a.time);                    // newest exit first, like the table
    const vol = sum(kids, (x) => x.volume);
    const w = (f) => (vol ? sum(kids, (x) => (f(x) || 0) * x.volume) / vol : 0);
    const mfe = vals(kids, (x) => x.mfe_pips), mae = vals(kids, (x) => x.mae_pips);
    const mx = vals(kids, (x) => x.max_rr), mn = vals(kids, (x) => x.min_rr);
    const parent = {
      ...kids[0],
      volume: Math.round(vol * 100) / 100,
      price: Math.round(w((x) => x.price) * 100000) / 100000,
      net_pips: kids.some((x) => x.net_pips == null) ? null : Math.round(w((x) => x.net_pips) * 10) / 10,
      mfe_pips: mfe.length ? Math.max(...mfe) : null,
      mae_pips: mae.length ? Math.max(...mae) : null,
      max_rr: mx.length ? Math.max(...mx) : null,
      min_rr: mn.length ? Math.min(...mn) : null,
      mae_usd: kids.some((x) => x.mae_usd == null) ? null : sum(kids, (x) => x.mae_usd),
      pnl: sum(kids, (x) => x.pnl),
    };
    html += closeRow(parent, "xgrp",
      ` <span class="exits-tag" title="Closed in ${kids.length} pieces. Close = average exit, Pips = lot-weighted average.">${kids.length} exits</span>`);
    for (const k of kids) html += closeRow(k, "kid");
  }
  return html;
}

export async function render(el) {
  let data;
  try { data = await api.journal(); }
  catch (e) { el.innerHTML = `<div class="banner danger">${esc(e.message)}</div>`; return; }

  if (!data.days.length) {
    el.innerHTML = `<div class="card"><div class="empty-note">No closed trades yet.</div></div>`;
    return;
  }

  offSec = (data.server_offset_h || 0) * 3600;
  el.innerHTML = data.days.map((d, i) => `
    <div class="journal-day">
      <div class="journal-day-head" data-idx="${i}">
        <span>${new Date(d.date + "T00:00:00").toLocaleDateString([], {
          weekday: "long", year: "numeric", month: "short", day: "numeric" })}</span>
        <span>
          <span class="mut" style="font-weight:400">${d.trades} trades · ${num(d.lots)} lots &nbsp;</span>
          <b class="num ${pnlClass(d.pnl)}">${money(d.pnl, { sign: true })}</b>
        </span>
      </div>
      <div class="journal-day-body ${i > 2 ? "hidden" : ""}">
        <div class="table-wrap"><table>
          <thead><tr><th>Time</th><th>Symbol</th><th>Side</th><th>Lots</th>
            <th>Entry</th><th>Close</th>
            <th title="Net pips the trade made, entry → close">Pips</th>
            <th title="Max favorable excursion — best pips it touched">Peak ▲</th>
            <th title="Max adverse excursion — worst pips against you">Peak ▼</th>
            <th title="Best R the trade reached (max favorable ÷ original risk)">Peak R▲</th>
            <th title="Worst R against you (max adverse ÷ original risk)">Peak R▼</th>
            <th title="Deepest the trade was underwater in $ (max adverse excursion in money) — how much heat even a winner took">Max Loss $</th>
            <th>P&amp;L</th><th title="What ended the trade">Closed by</th><th>Source</th></tr></thead>
          <tbody>
          ${tradeRows(d.closes)}
          </tbody>
        </table></div>
      </div>
    </div>`).join("");

  el.querySelectorAll(".journal-day-head").forEach((head) => {
    head.onclick = () => head.nextElementSibling.classList.toggle("hidden");
  });
}


