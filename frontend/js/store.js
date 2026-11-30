// Live state store: WebSocket feed with polling fallback + pub/sub.
import { api, acctBase } from "./api.js";
import { setCurrency } from "./util.js";

const listeners = new Set();
export const state = {
  live: null,       // latest overview payload from the backend monitor
  wsOk: false,
};

export function subscribe(fn) {
  listeners.add(fn);
  if (state.live) fn(state.live);
  return () => listeners.delete(fn);
}

function emit() {
  if (state.live?.account?.currency) setCurrency(state.live.account.currency);   // ¢ on cent accounts
  for (const fn of listeners) {
    try { fn(state.live); } catch (e) { console.error("listener failed", e); }
  }
}

let pollTimer = null;

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    try {
      state.live = await api.overview();
      emit();
    } catch { /* backend down; keep last state */ }
  }, 2500);
}

function stopPolling() {
  clearInterval(pollTimer);
  pollTimer = null;
}

export function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}${acctBase}/ws`);
  ws.onmessage = (ev) => {
    state.live = JSON.parse(ev.data);
    state.wsOk = true;
    stopPolling();
    emit();
  };
  ws.onclose = ws.onerror = () => {
    state.wsOk = false;
    startPolling();
    setTimeout(connect, 4000);
    ws.onclose = ws.onerror = null;
  };
}
