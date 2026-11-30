// Which account this browser is looking at. Account 1 is this desk; any other id is
// relayed by the backend to that account's own desk under /a/<id>/.
// "self" = the desk serving this page; any other id is reached through /a/<id>/ on this desk.
export const acctId = (() => { try { return sessionStorage.getItem("vd.acct") || "self"; } catch { return "self"; } })();
export const acctBase = acctId === "self" ? "" : `/a/${acctId}`;

async function req(method, path, body) {
  // account-independent pages (news wire, calendar) are always served by this desk
  const url = /^\/api\/(accounts|hotnews|econcal|newsbias|iranbrief|setups)/.test(path) ? path : acctBase + path;
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      if (Array.isArray(j.detail)) {
        // FastAPI validation errors arrive as a list of objects; passing that
        // straight to Error() renders "[object Object]" in the UI.
        detail = j.detail.map((e) => {
          const where = (e.loc || []).filter((x) => x !== "body").join(".");
          return where ? `${where}: ${e.msg}` : e.msg;
        }).join("; ");
      } else if (typeof j.detail === "string") {
        detail = j.detail;
      } else if (j.detail) {
        detail = JSON.stringify(j.detail);
      }
    } catch { /* non-JSON body: keep the status text */ }
    throw new Error(detail);
  }
  return res.json();
}

function rangeQs({ days, date, start, end } = {}) {
  if (date) return "date=" + encodeURIComponent(date);
  if (start) return new URLSearchParams({ start, end: end || "" }).toString();
  return "days=" + (days || 7);
}

export const api = {
  accounts: () => req("GET", "/api/accounts"),
  openTerminal: (id) => req("POST", `/api/accounts/${encodeURIComponent(id)}/open-terminal`),
  startDesk: (id) => req("POST", `/api/accounts/${encodeURIComponent(id)}/start-desk`),
  brokers: () => req("GET", "/api/accounts/brokers"),
  addAccount: (body) => req("POST", "/api/accounts/add", body),
  removable: () => req("GET", "/api/accounts/removable"),
  removeAccount: (id, body) => req("POST", `/api/accounts/${encodeURIComponent(id)}/remove`, body),
  candles: (symbol, tf, count) => req("GET",
    `/api/candles?symbol=${encodeURIComponent(symbol)}&tf=${tf}&count=${count}`),
  overview: () => req("GET", "/api/overview"),
  calendar: (y, m) => req("GET", `/api/calendar?year=${y}&month=${m}`),
  calendarYear: (y) => req("GET", `/api/calendar/year?year=${y}`),
  positions: () => req("GET", "/api/positions"),
  closePosition: (ticket) => req("POST", "/api/positions/close", { ticket }),
  stopQuote: (b) => req("POST", "/api/positions/stop", { ...b, apply: false }),
  setStop: (b) => req("POST", "/api/positions/stop", { ...b, apply: true }),
  partialQuote: (b) => req("POST", "/api/positions/partial", { ...b, apply: false }),
  partialClose: (b) => req("POST", "/api/positions/partial", { ...b, apply: true }),
  journal: (daysBack) => req("GET", daysBack ? `/api/journal?days_back=${daysBack}` : "/api/journal"),
  tradeTag: (positionId, tag) => req("POST", "/api/trade_tag", { position_id: positionId, tag }),
  tradeTags: () => req("GET", "/api/trade_tags"),
  setupsAll: () => req("GET", "/api/setups/all"),   // every account's closed trades (host desk)
  analytics: () => req("GET", "/api/analytics"),
  score: () => req("GET", "/api/score"),
  snapshots: (h = 24) => req("GET", `/api/snapshots?hours=${h}`),
  imBars: (label, mode = "intraday") => req("GET", `/api/imview/bars?label=${label}&mode=${mode}`),
  imAnalysis: (mode = "intraday") => req("GET", `/api/imview/analysis?mode=${mode}`),
  iranBrief: (dayStart) => req("GET", `/api/iranbrief?day_start=${Math.floor(dayStart)}`),
  newsBias: (dayStart) => req("GET", `/api/newsbias?day_start=${Math.floor(dayStart)}`),
  hotnews: (hours = 48) => req("GET", `/api/hotnews?hours=${hours}`),
  econMoves: (events) => req("POST", "/api/econcal/moves", { events }),
  econcal: (fromTs, toTs) => req("GET", `/api/econcal?from_ts=${Math.floor(fromTs)}&to_ts=${Math.ceil(toTs)}`),
  econDetail: (e) => req("GET", "/api/econcal/detail?" + new URLSearchParams({
    title: e.title || "", country: e.country || "", indicator: e.indicator || "", currency: e.currency || "",
    around: String(Math.floor(e.ts || 0)), comment: (e.comment || "").slice(0, 600) })),
  // range query: { date } one day, { start, end } dates (YYYY-MM-DD, inclusive), or { days }
  balanceCurve: (q = { days: 7 }) => req("GET", `/api/balance_curve?${rangeQs(typeof q === "number" ? { days: q } : q)}`),
  rangeStats: (q = {}) => req("GET", `/api/range_stats?${rangeQs(q)}`),
  symbolDays: (q = {}) => req("GET", `/api/symbol_days?${rangeQs(q)}`),
  settings: () => req("GET", "/api/settings"),
  saveSettings: (partial) => req("PUT", "/api/settings", partial),
  symbols: (q) => req("GET", `/api/symbols?q=${encodeURIComponent(q)}`),
  symbol: (name) => req("GET", `/api/symbol/${encodeURIComponent(name)}`),
  suggest: (symbol, side) =>
    req("GET", `/api/suggest?symbol=${encodeURIComponent(symbol)}&side=${side}`),
  tradeCheck: (t) => req("POST", "/api/trade/check", t),
  tradeExecute: (t) => req("POST", "/api/trade/execute", t),
  events: (params = "") => req("GET", `/api/events${params}`),

  // ---- FundingPips desk ----
  prop: () => req("GET", "/api/prop"),
  manage: () => req("GET", "/api/manage"),
  market: (symbol) => req("GET", `/api/market?symbol=${encodeURIComponent(symbol)}`),
  marketWatch: (symbols = "") =>
    req("GET", `/api/market/watch?symbols=${encodeURIComponent(symbols)}`),

  // ---- calculators ----
  calcLeverage: (scope = "gold") =>
    req("GET", `/api/calc/leverage?symbols=${encodeURIComponent(scope)}`),
  calcPairs: (q = "") => req("GET", `/api/calc/pairs?q=${encodeURIComponent(q)}`),
  calcLotSize: (b) => req("POST", "/api/calc/lot-size", b),
  calcPosition: (b) => req("POST", "/api/calc/position-size", b),
  calcMargin: (b) => req("POST", "/api/calc/margin", b),
  calcPL: (b) => req("POST", "/api/calc/profit-loss", b),
  calcSwap: (b) => req("POST", "/api/calc/swap", b),
  calcConvert: (b) => req("POST", "/api/calc/convert", b),
  news: () => req("GET", "/api/news"),
  newsRefresh: () => req("POST", "/api/news/refresh"),
  ticker: () => req("GET", "/api/ticker"),
  bonds: () => req("GET", "/api/bonds"),
  ema: () => req("GET", "/api/ema"),
  emaTrades: (limit = 200) => req("GET", `/api/ema/trades?limit=${limit}`),
  emaConfig: (p) => req("PUT", "/api/ema/config", p),
  killswitch: () => req("GET", "/api/killswitch"),
  armKill: (body) => req("POST", "/api/killswitch/arm", body),
  disarmKill: (phrase) => req("POST", "/api/killswitch/disarm", { phrase }),
  strike: (delta, note = "") => req("POST", "/api/prop/strike", { delta, note }),

  // ---- PO3 signal bot ----
  po3: () => req("GET", "/api/po3"),
  po3Trades: (limit = 200) => req("GET", `/api/po3/trades?limit=${limit}`),
  po3Config: (partial) => req("PUT", "/api/po3/config", partial),
  po3Reset: () => req("POST", "/api/po3/reset"),
};
