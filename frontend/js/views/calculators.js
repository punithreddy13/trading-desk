// Trading calculators. Every figure is priced by the connected terminal, not
// by pips x pip_value — that field is 100x wrong for gold on this broker.
import { $, $$, money, num, esc, toast } from "../util.js";
import { api } from "../api.js";

const TABS = [
  ["lot", "Lot Size"], ["ccy", "Currency"], ["pos", "Position Size"],
  ["margin", "Margin"], ["pl", "Profit/Loss"], ["swap", "Swap"],
  ["lev", "Margin & Leverage"],
];

const CCYS = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "INR"];

let active = "lot";
let pairs = [];
let acct = null;
let built = false;

function field(label, id, opts = {}) {
  const { type = "number", ph = "", step = "any", hint = "", value = "" } = opts;
  return `<div class="field">
    <label>${label}</label>
    <input type="${type}" id="${id}" step="${step}" placeholder="${esc(ph)}"
           value="${esc(value)}" autocomplete="off">
    ${hint ? `<div class="hint">${hint}</div>` : ""}
  </div>`;
}

function symbolField(id, value = "") {
  return `<div class="field">
    <label>Instrument</label>
    <input id="${id}" list="calc-pairs" placeholder="EURUSD" value="${esc(value)}"
           autocomplete="off" spellcheck="false">
    <div class="hint">your broker's own symbols — suffixes and all</div>
  </div>`;
}

function sideField(id) {
  return `<div class="field">
    <label>Direction</label>
    <select id="${id}"><option value="buy">Buy / Long</option>
      <option value="sell">Sell / Short</option></select>
  </div>`;
}

function forms() {
  const bal = acct ? acct.balance.toFixed(2) : "";
  const cur = acct ? acct.currency : "USD";
  return {
    lot: `
      <div class="field"><label>Account currency</label>
        <input value="${esc(cur)}" disabled>
        <div class="hint">read from the connected account</div></div>
      ${field(`Account balance (${cur})`, "l-bal", { ph: "10000", value: bal })}
      ${field("Risk percentage (%)", "l-risk", { ph: "1", step: "0.1", value: "1" })}
      <div class="field">
        <label>Stop loss — how do you want to enter it?</label>
        <select id="l-mode">
          <option value="pips">Distance in pips</option>
          <option value="price">Stop price (where my stop sits)</option>
        </select>
      </div>
      ${field("Stop loss (pips)", "l-sl", { ph: "30" })}
      ${field("Stop price", "l-slprice", { ph: "4372.129" })}
      ${symbolField("l-sym", "XAUUSD")}`,
    ccy: `
      ${field("Amount", "c-amt", { ph: "1000", value: "1000" })}
      <div class="two-col">
        <div class="field"><label>From</label><select id="c-from">
          ${CCYS.map((c) => `<option ${c === cur ? "selected" : ""}>${c}</option>`).join("")}
        </select></div>
        <div class="field"><label>To</label><select id="c-to">
          ${CCYS.map((c) => `<option ${c === "EUR" ? "selected" : ""}>${c}</option>`).join("")}
        </select></div>
      </div>`,
    pos: `${symbolField("p-sym", "XAUUSD")}${field("Lot size", "p-lots", { ph: "1.00", value: "1" })}`,
    margin: `${symbolField("m-sym", "EURUSD")}${field("Lot size", "m-lots", { ph: "1.00", value: "1" })}
      ${sideField("m-side")}`,
    pl: `${symbolField("q-sym", "XAUUSD")}${sideField("q-side")}
      ${field("Lot size", "q-lots", { ph: "1.00", value: "1" })}
      ${field("Entry price", "q-entry", { ph: "4300" })}
      ${field("Exit price", "q-exit", { ph: "4350" })}`,
    lev: `
      <div class="field">
        <label>Scan</label>
        <select id="v-scope">
          <option value="gold">Gold — every variant this broker lists</option>
          <option value="all">All majors — FX, metals, indices, crypto</option>
        </select>
        <div class="hint">sorted priciest first: lowest effective leverage on top</div>
      </div>
      <div class="note">Your account's advertised leverage is a <b>ceiling, not a
        promise</b>. Brokers set margin per instrument, and the difference is
        large enough to decide what you can actually open.</div>`,
    swap: `${symbolField("s-sym", "XAUUSD")}${field("Lot size", "s-lots", { ph: "1.00", value: "1" })}
      ${sideField("s-side")}${field("Nights held", "s-nights", { ph: "1", step: "1", value: "1" })}`,
  };
}

const LABEL = {
  lev: "Scan margin & leverage",
  lot: "Calculate Lot Size", ccy: "Convert", pos: "Calculate Position Size",
  margin: "Calculate Margin", pl: "Calculate Profit/Loss", swap: "Calculate Swap",
};

function row(k, v, cls = "") {
  return `<div class="res-row"><span class="res-k">${k}</span>
    <span class="res-v ${cls}">${v}</span></div>`;
}

function renderResult(tab, r) {
  if (tab === "lot") {
    return `
      ${r.warnings.map((w) => `<div class="banner warning"><div class="banner-body">${esc(w)}</div></div>`).join("")}
      ${r.suggest ? `<button class="btn primary" id="calc-suggest"
        data-mode="${esc(r.suggest.mode)}" data-value="${r.suggest.value}"
        style="width:100%;margin-bottom:12px">${esc(r.suggest.label)}</button>` : ""}
      <div class="res-hero ${r.lots > 0 ? "" : "neg"}">${num(r.lots)} <small>lots</small></div>
      ${r.below_minimum ? `<div class="res-row"><span class="res-k">Why zero</span>
        <span class="res-v neg">the ${num(r.volume_min)} minimum lot risks
        ${money(r.min_lot_risk)}, over your ${money(r.risk_budget)} budget</span></div>` : ""}
      ${row("Risk amount", money(r.actual_risk))}
      ${row("Pip value (per lot)", money(r.pip_value_per_lot))}
      <details class="res-more"><summary>Show the working</summary>
        ${row("Risk budget", money(r.risk_budget))}
        ${row("% of balance", r.risk_pct_of_balance === null ? "—" : num(r.risk_pct_of_balance, 3) + "%")}
        ${row("Stop distance", `${num(r.sl_distance)} (${num(r.sl_pips, 1)} pips)`)}
        ${r.sl_price ? row("Stop price", r.sl_price) : ""}
        ${row("Loss per lot at your stop", money(r.loss_per_lot_at_sl), "neg")}
        ${row("Margin required", r.margin_required === null ? "—" : money(r.margin_required))}
        ${row("Pip size used", r.pip_size)}
        ${row("Unrounded", num(r.raw_lots, 4) + ` → rounded down to the ${r.volume_step} step`, "mut")}
        ${row("Entry price used", r.entry, "mut")}
      </details>`;
  }
  if (tab === "ccy") {
    return `<div class="res-hero">${num(r.result)} <small>${esc(r.to)}</small></div>
      ${row("Rate", num(r.rate, 6))}
      ${row(`${num(r.amount)} ${esc(r.from)} =`, `${num(r.result)} ${esc(r.to)}`)}
      ${row("Source", esc(r.via), "mut")}`;
  }
  if (tab === "pos") {
    return `<div class="res-hero">${num(r.notional_quote)} <small>${esc(r.quote_currency)}</small></div>
      ${row("Units", num(r.units, 4) + (r.base_currency ? ` ${esc(r.base_currency)}` : ""))}
      ${row("Contract size", num(r.contract_size, 0) + " per lot")}
      ${row("Pip value", r.pip_value ? money(r.pip_value.at_lots) + ` at ${num(r.lots)} lots` : "—")}
      ${row("Margin required", r.margin_required === null ? "—" : money(r.margin_required))}
      ${row("Effective leverage", r.leverage_used ? r.leverage_used + ":1" : "—")}
      ${row("Price used", r.price, "mut")}`;
  }
  if (tab === "margin") {
    return `<div class="res-hero ${r.affordable ? "" : "neg"}">${num(r.margin)} <small>${esc(r.margin_currency)}</small></div>
      ${r.affordable ? "" : `<div class="banner danger"><div class="banner-body">
        This exceeds your free margin — the broker will reject it.</div></div>`}
      ${row("Notional", money(r.notional))}
      ${row("Effective leverage", r.effective_leverage ? r.effective_leverage + ":1" : "—")}
      ${row("Account leverage", r.account_leverage ? r.account_leverage + ":1" : "—", "mut")}
      ${row("Free margin now", money(r.free_margin))}
      ${row("Free margin after", money(r.free_margin_after),
            r.free_margin_after > 0 ? "" : "neg")}`;
  }
  if (tab === "pl") {
    return `<div class="res-hero ${r.profit > 0 ? "pos" : r.profit < 0 ? "neg" : ""}">
        ${money(r.profit, { sign: true })} <small>${esc(r.currency)}</small></div>
      ${row("Move", num(r.price_move) + ` (${num(r.pips, 1)} pips)`)}
      ${row("Per pip", r.per_pip === null ? "—" : money(r.per_pip))}
      ${row("% of balance", r.pct_of_balance === null ? "—" : num(r.pct_of_balance, 3) + "%",
            r.pct_of_balance > 0 ? "pos" : "neg")}
      ${row("Pip size used", r.pip_size, "mut")}`;
  }
  if (tab === "lev") {
    const rows = r.rows || [];
    const worst = rows[0];
    return `
      <div class="res-hero">${worst ? num(worst.leverage, 0) : "—"}<small>:1 lowest</small></div>
      ${row("Account says", r.account_leverage + ":1")}
      ${row("Free margin", money(r.free_margin))}
      <div class="table-wrap" style="margin-top:12px"><table>
        <thead><tr><th>Symbol</th><th class="r">Contract</th>
          <th class="r">Notional/lot</th><th class="r">Margin/lot</th>
          <th class="r">Leverage</th><th class="r">Min-lot cost</th>
          <th class="r">Max lots</th></tr></thead>
        <tbody>${rows.map((x) => `<tr class="${x.capped ? "tier1" : ""}">
          <td><b>${esc(x.symbol)}</b>${x.capped
            ? ` <span class="inv-tag">CAPPED</span>` : ""}</td>
          <td class="r mono">${num(x.contract_size, 0)}</td>
          <td class="r mono">${num(x.notional_per_lot, 0)}</td>
          <td class="r mono">${money(x.margin_per_lot)}</td>
          <td class="r mono ${x.capped ? "neg" : ""}">${num(x.leverage, 0)}:1</td>
          <td class="r mono ${x.affordable_min_lot ? "" : "neg"}">${money(x.min_lot_margin)}</td>
          <td class="r mono">${num(x.max_lots_free_margin, 2)}</td>
        </tr>`).join("")}</tbody></table></div>
      ${r.skipped?.length ? `<div class="note" style="margin-top:10px">
        Skipped: ${r.skipped.map((x) => esc(x.symbol) + " (" + esc(x.why) + ")").join("; ")}
      </div>` : ""}
      <div class="note" style="margin-top:10px"><b>CAPPED</b> means the broker
        margins that instrument well below your account leverage. "Max lots" is
        what your current free margin could open — margin, not your risk rule,
        is often the real ceiling.</div>`;
  }
  return `<div class="res-hero ${r.total < 0 ? "neg" : "pos"}">
      ${r.total === null ? "—" : money(r.total, { sign: true })}
      <small>${r.nights} night${r.nights > 1 ? "s" : ""}</small></div>
    ${r.note ? `<div class="banner warning"><div class="banner-body">${esc(r.note)}</div></div>` : ""}
    ${row("Per night", r.per_night === null ? "—" : money(r.per_night, { sign: true }),
          r.per_night < 0 ? "neg" : "pos")}
    ${row("Broker swap rate", num(r.swap_rate, 4) + ` (${esc(r.swap_mode_label)})`)}
    ${row("Triple swap day", esc(r.triple_day_label || "—"), "mut")}`;
}

async function calculate(el) {
  const g = (id) => Number($(`#${id}`, el).value);
  const s = (id) => $(`#${id}`, el).value.trim();
  let r;
  try {
    if (active === "lot") {
      const byPrice = s("l-mode") === "price";
      r = await api.calcLotSize({
        symbol: s("l-sym"), balance: g("l-bal"), risk_pct: g("l-risk"),
        sl_pips: byPrice ? null : g("l-sl"),
        sl_price: byPrice ? g("l-slprice") : null,
      });
    } else if (active === "ccy") {
      r = await api.calcConvert({ amount: g("c-amt"), from_ccy: s("c-from"),
        to_ccy: s("c-to") });
    } else if (active === "pos") {
      r = await api.calcPosition({ symbol: s("p-sym"), lots: g("p-lots") });
    } else if (active === "margin") {
      r = await api.calcMargin({ symbol: s("m-sym"), lots: g("m-lots"), side: s("m-side") });
    } else if (active === "pl") {
      r = await api.calcPL({ symbol: s("q-sym"), side: s("q-side"), lots: g("q-lots"),
        entry: g("q-entry"), exit_price: g("q-exit") });
    } else if (active === "lev") {
      r = await api.calcLeverage(s("v-scope"));
    } else {
      r = await api.calcSwap({ symbol: s("s-sym"), lots: g("s-lots"),
        side: s("s-side"), nights: g("s-nights") });
    }
  } catch (e) {
    $("#calc-result", el).innerHTML =
      `<div class="banner danger"><div class="banner-body">${esc(e.message)}</div></div>`;
    return;
  }
  $("#calc-result", el).innerHTML = renderResult(active, r);

  // one-click "you meant a stop price" fix: flip the mode, carry the number
  // over, recalculate. Telling someone to change a dropdown and retype is how
  // a correct warning still leaves them stuck on a wrong answer.
  const fix = $("#calc-suggest", el);
  if (fix) {
    fix.onclick = () => {
      $("#l-mode", el).value = "price";
      $("#l-slprice", el).value = fix.dataset.value;
      syncSlMode(el);
      calculate(el);
    };
  }
}

function syncSlMode(el) {
  const byPrice = $("#l-mode", el)?.value === "price";
  const pipsField = $("#l-sl", el)?.closest(".field");
  const priceField = $("#l-slprice", el)?.closest(".field");
  if (pipsField) pipsField.style.display = byPrice ? "none" : "";
  if (priceField) priceField.style.display = byPrice ? "" : "none";
}

function paint(el) {
  $$("#calc-tabs a", el).forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === active));
  $("#calc-form", el).innerHTML = forms()[active];
  $("#calc-go", el).textContent = LABEL[active];
  $("#calc-result", el).innerHTML =
    `<div class="empty-note">Fill the form and calculate.</div>`;
  const mode = $("#l-mode", el);
  if (mode) {
    mode.onchange = () => syncSlMode(el);
    syncSlMode(el);
  }
}

export async function render(el) {
  if (built && $("#calc-go", el)) return;
  try {
    acct = await api.overview().then((o) => o.account);
    pairs = (await api.calcPairs()).symbols;
  } catch { /* offline: the form still works, just without prefill */ }

  el.innerHTML = `
  <div class="calc-tabs" id="calc-tabs">
    ${TABS.map(([k, label]) =>
      `<a data-tab="${k}" class="${k === active ? "active" : ""}">${label}</a>`).join("")}
  </div>
  <datalist id="calc-pairs">${pairs.map((p) => `<option value="${esc(p)}">`).join("")}</datalist>
  <div class="two-col calc-wrap">
    <div class="card">
      <div id="calc-form"></div>
      <button class="btn primary lg" id="calc-go" style="width:100%">Calculate</button>
    </div>
    <div class="card">
      <div class="card-title">Result</div>
      <div id="calc-result"><div class="empty-note">Fill the form and calculate.</div></div>
      <div class="note" style="margin-top:14px">Priced by your live terminal via
        <code>order_calc_profit</code> / <code>order_calc_margin</code> — the same
        calls the server runs at fill time. This deliberately avoids the
        <code>tick_value</code> formula, which this broker reports
        <b>100&times; wrong</b> for gold.</div>
    </div>
  </div>`;

  $$("#calc-tabs a", el).forEach((a) => {
    a.onclick = () => { active = a.dataset.tab; paint(el); };
  });
  $("#calc-go", el).onclick = () => calculate(el);
  el.onkeydown = (e) => { if (e.key === "Enter") calculate(el); };
  paint(el);
  built = true;
}

export function teardown() {
  built = false;
}
