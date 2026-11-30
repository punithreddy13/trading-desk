import { $, money, num, esc, toast } from "../util.js";
import { api } from "../api.js";

let quoteTimer = null;
let lastCheck = null;      // last risk-check result
let lastCheckKey = null;   // form snapshot the check belongs to
let symInfo = null;

function formKey(t) { return JSON.stringify(t); }

function readForm(el) {
  return {
    symbol: $("#ex-symbol", el).value.trim(),
    side: $("#ex-side", el).dataset.side || "buy",
    lots: parseFloat($("#ex-lots", el).value) || 0,
    sl: parseFloat($("#ex-sl", el).value) || 0,
    tp: parseFloat($("#ex-tp", el).value) || 0,
  };
}

function renderChecks(el, result) {
  const box = $("#ex-checks", el);
  if (!result) { box.innerHTML = ""; return; }
  const icons = { pass: "✓", warn: "⚠", block: "⛔" };
  box.innerHTML = `
    <div class="verdict ${result.verdict}">${result.verdict === "blocked" ? "trade blocked" : result.verdict}</div>
    <div class="grid stats-grid" style="margin-top:10px">
      <div class="stat"><div class="stat-label">Est. entry</div>
        <div class="stat-value">${result.estimate.entry ?? "—"}</div></div>
      <div class="stat"><div class="stat-label">Est. risk at SL</div>
        <div class="stat-value ${result.estimate.sl_risk ? "neg" : "mut"}">
          ${result.estimate.sl_risk !== null ? money(result.estimate.sl_risk) : "no SL"}</div></div>
      <div class="stat"><div class="stat-label">Margin required</div>
        <div class="stat-value">${result.estimate.margin !== null ? money(result.estimate.margin) : "—"}</div></div>
    </div>
    <div class="check-list">
      ${result.checks.map((c) => `
        <div class="check-item ${c.status}">
          <span class="ci-ico">${icons[c.status]}</span>
          <span>${esc(c.message)}</span>
        </div>`).join("")}
      ${result.checks.length === 0 ? `<div class="check-item pass"><span class="ci-ico">✓</span><span>All rules pass.</span></div>` : ""}
    </div>`;
  const btn = $("#ex-submit", el);
  btn.disabled = result.verdict === "blocked";
  btn.textContent = result.verdict === "blocked" ? "blocked by risk rules"
    : `execute ${$("#ex-side", el).dataset.side} order`;
}

async function autofill(el) {
  const sym = $("#ex-symbol", el).value.trim();
  if (!sym) return;
  const side = $("#ex-side", el).dataset.side;
  try {
    const s = await api.suggest(sym, side);
    if (!s.ok) { toast(s.error || "no suggestion available", "err"); return; }
    $("#ex-lots", el).value = s.lots;
    $("#ex-sl", el).value = s.sl;
    $("#ex-tp", el).value = s.tp;
    $("#ex-risk", el).value = s.risk_budget;
    const hint = $("#ex-autofill-note", el);
    if (hint) {
      hint.innerHTML = `auto-filled · entry ~<b>${s.entry}</b> · est. risk
        <b class="${s.est_risk > s.risk_budget * 1.05 ? "neg" : ""}">${s.est_risk !== null ? money(s.est_risk) : "?"}</b>
        · ${esc(s.note)} — adjust freely, then <b>check risk</b>`;
    }
    // suggestion changed the order — any previous risk check is stale
    lastCheck = null; lastCheckKey = null;
    const btn = $("#ex-submit", el);
    btn.disabled = true; btn.textContent = "run check first";
  } catch (e) {
    toast(`autofill failed: ${e.message}`, "err");
  }
}

async function pollQuote(el) {
  const sym = $("#ex-symbol", el)?.value.trim();
  if (!sym) return;
  try {
    symInfo = await api.symbol(sym);
    const q = $("#ex-quote", el);
    if (q) q.innerHTML = `
      <span class="mut">bid</span> <b class="num">${symInfo.bid}</b> &nbsp;
      <span class="mut">ask</span> <b class="num">${symInfo.ask}</b> &nbsp;
      <span class="mut">spread</span> <span class="num">${num(symInfo.spread, symInfo.digits)}</span>
      <span class="mut" style="margin-left:10px">min ${symInfo.volume_min} · step ${symInfo.volume_step} · tick $${num(symInfo.tick_value, 2)}/${symInfo.tick_size}</span>`;
  } catch { symInfo = null; }
}

export function render(el, live) {
  clearInterval(quoteTimer);
  const guard = live?.live_guard;

  el.innerHTML = `
  ${guard ? `<div class="banner danger">${esc(guard)}</div>` : ""}
  <div class="two-col">
    <div class="card">
      <div class="card-title">New order — checked against your risk rules first</div>
      <div class="field">
        <label>Symbol</label>
        <input id="ex-symbol" list="ex-symlist" placeholder="XAUUSDz, BTCUSDz, EURUSDz…" autocomplete="off">
        <datalist id="ex-symlist"></datalist>
        <div class="hint" id="ex-quote">type a symbol to see live quote</div>
        <div class="hint" id="ex-autofill-note"></div>
      </div>
      <div class="field">
        <label>Direction</label>
        <div style="display:flex;gap:8px" id="ex-side" data-side="buy">
          <button class="btn buy" id="ex-buy" style="flex:1">BUY</button>
          <button class="btn" id="ex-sell" style="flex:1">SELL</button>
        </div>
      </div>
      <div class="form-grid">
        <div class="field"><label>Lot size</label>
          <input id="ex-lots" type="number" step="0.01" min="0" placeholder="0.01"></div>
        <div class="field"><label>Stop loss (price)</label>
          <input id="ex-sl" type="number" step="any" min="0" placeholder="required"></div>
        <div class="field"><label>Take profit (price)</label>
          <input id="ex-tp" type="number" step="any" min="0" placeholder="optional"></div>
        <div class="field"><label>Size by risk $</label>
          <div style="display:flex;gap:6px">
            <input id="ex-risk" type="number" step="0.5" min="0" placeholder="e.g. 5">
            <button class="btn sm" id="ex-size" title="compute lots from SL distance and risk $">size</button>
          </div>
          <div class="hint">needs symbol + SL set</div>
        </div>
      </div>
      <div style="display:flex;gap:10px;margin-top:6px">
        <button class="btn primary" id="ex-check" style="flex:1">check risk</button>
        <button class="btn buy" id="ex-submit" style="flex:1.4" disabled>run check first</button>
      </div>
    </div>
    <div class="card">
      <div class="card-title">Risk verdict</div>
      <div id="ex-checks"><div class="empty-note">Fill the order and press <b>check risk</b>.<br>
        Every order is re-validated server-side before execution — the backend blocks rule-breaking trades even if this page is bypassed.</div></div>
    </div>
  </div>`;

  const setSide = (side) => {
    $("#ex-side", el).dataset.side = side;
    $("#ex-buy", el).className = side === "buy" ? "btn buy" : "btn";
    $("#ex-sell", el).className = side === "sell" ? "btn sell" : "btn";
    const btn = $("#ex-submit", el);
    btn.className = side === "buy" ? "btn buy" : "btn sell";
    lastCheck = null; lastCheckKey = null;
    renderChecks(el, null);
    btn.disabled = true; btn.textContent = "run check first";
    autofill(el);  // SL/TP flip sides — refresh the suggestion
  };
  $("#ex-buy", el).onclick = () => setSide("buy");
  $("#ex-sell", el).onclick = () => setSide("sell");

  $("#ex-symbol", el).oninput = async (e) => {
    const q = e.target.value.trim();
    if (q.length >= 2) {
      try {
        const r = await api.symbols(q);
        $("#ex-symlist", el).innerHTML =
          r.symbols.map((s) => `<option value="${esc(s.symbol)}">${esc(s.description)}</option>`).join("");
      } catch { /* noop */ }
    }
    pollQuote(el);
  };
  // fires on datalist pick or field blur — a committed symbol choice
  $("#ex-symbol", el).onchange = () => { pollQuote(el); autofill(el); };

  // prefill with the most recently traded pair and suggest a full order
  if (live?.last_symbol) {
    $("#ex-symbol", el).value = live.last_symbol;
    pollQuote(el);
    autofill(el);
  }

  ["ex-lots", "ex-sl", "ex-tp"].forEach((id) => {
    $("#" + id, el).oninput = () => {
      if (lastCheckKey && formKey(readForm(el)) !== lastCheckKey) {
        const btn = $("#ex-submit", el);
        btn.disabled = true; btn.textContent = "inputs changed — re-check";
      }
    };
  });

  $("#ex-size", el).onclick = () => {
    const riskUsd = parseFloat($("#ex-risk", el).value) || 0;
    const sl = parseFloat($("#ex-sl", el).value) || 0;
    if (!symInfo || !sl || !riskUsd) {
      toast("need symbol, SL and risk $ first", "err"); return;
    }
    const side = $("#ex-side", el).dataset.side;
    const entry = side === "buy" ? symInfo.ask : symInfo.bid;
    const dist = Math.abs(entry - sl);
    if (!dist || !symInfo.tick_size || !symInfo.tick_value) {
      toast("cannot compute — bad SL distance", "err"); return;
    }
    const lossPerLot = (dist / symInfo.tick_size) * symInfo.tick_value;
    let lots = riskUsd / lossPerLot;
    const step = symInfo.volume_step || 0.01;
    lots = Math.max(symInfo.volume_min, Math.floor(lots / step) * step);
    $("#ex-lots", el).value = lots.toFixed(2);
    toast(`sized to ${lots.toFixed(2)} lots ≈ ${money(lossPerLot * lots)} risk at SL`);
  };

  $("#ex-check", el).onclick = async () => {
    const t = readForm(el);
    if (!t.symbol || !t.lots) { toast("symbol and lots are required", "err"); return; }
    try {
      lastCheck = await api.tradeCheck(t);
      lastCheckKey = formKey(t);
      renderChecks(el, lastCheck);
    } catch (e) { toast(`check failed: ${e.message}`, "err"); }
  };

  $("#ex-submit", el).onclick = async () => {
    const t = readForm(el);
    if (formKey(t) !== lastCheckKey || !lastCheck) {
      toast("inputs changed — run the risk check again", "err"); return;
    }
    if (lastCheck.verdict !== "safe" &&
        !confirm(`Risk verdict is "${lastCheck.verdict.toUpperCase()}". Execute anyway?`)) return;
    const btn = $("#ex-submit", el);
    btn.disabled = true;
    try {
      const r = await api.tradeExecute(t);
      if (r.blocked) {
        renderChecks(el, r);
        toast("trade BLOCKED by risk rules", "err");
      } else if (r.executed) {
        toast(`filled: ${t.side} ${t.lots} ${t.symbol} @ ${r.order?.price ?? "market"}`, "ok");
        lastCheck = null; lastCheckKey = null;
        renderChecks(el, null);
        btn.textContent = "run check first";
      } else {
        toast(`broker rejected: ${r.message}`, "err");
        btn.disabled = false;
      }
    } catch (e) {
      toast(`execute failed: ${e.message}`, "err");
      btn.disabled = false;
    }
  };

  quoteTimer = setInterval(() => pollQuote(el), 3000);
}

export function teardown() { clearInterval(quoteTimer); }
