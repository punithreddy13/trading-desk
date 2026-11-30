// "+ Add account" (bottom of the account drop-down): pick Exness or Vantage, a name, and what the
// desk may do. The desk copies that broker's MT5 terminal for the new account, makes a desk for it
// (monitor-only by default) and opens the terminal so you log in there -- the desk never sees the password.
import { esc, toast } from "./util.js";
import { api } from "./api.js";

let box = null;
function close() { if (box && !box.dataset.busy) { box.remove(); box = null; } }

export async function openAddAccount(existingNames = []) {
  close();
  box = document.createElement("div");
  box.className = "aa-back";
  box.innerHTML = `<div class="aa-box" role="dialog" aria-modal="true" aria-labelledby="aa-h">
    <div class="aa-head"><b id="aa-h">Add an MT5 account</b><button type="button" class="aa-x" aria-label="Close">×</button></div>
    <div class="aa-body"><div class="empty-note">Looking for installed MT5 terminals…</div></div></div>`;
  document.body.appendChild(box);
  box.addEventListener("click", (e) => { if (e.target === box || e.target.closest(".aa-x, .aa-cancel")) close(); });
  const body = box.querySelector(".aa-body");
  let info;
  try { info = await api.brokers(); } catch (e) { body.innerHTML = `<div class="aa-err">${esc(e.message)}</div>`; return; }
  const have = new Set(info.brokers || []);
  // "MT5" = MetaQuotes' own plain MetaTrader 5: it logs into any broker (FundingPips, BlueGuardian, ...)
  const brokers = ["Exness", "Vantage", "MT5"];
  const LABEL = { MT5: "MT5 Terminal" };
  const SUB = { MT5: "any broker" };
  const termName = (b) => (b === "MT5" ? "plain MetaTrader 5" : `${b} MT5`);
  let broker = brokers.find((b) => have.has(b)) || "Exness";
  const nextName = (b) => {
    for (let n = 2; n < 50; n++) { const nm = `${b} #${n}`; if (!existingNames.some((x) => x.toLowerCase().startsWith(nm.toLowerCase()))) return nm; }
    return `${b} new`;
  };
  body.innerHTML = `<div class="aa-wait" hidden><span class="aa-spin"></span><span class="aa-wtxt"></span>
      <small>about 30 seconds</small></div><div class="aa-form">
    <div class="aa-step">1 · Broker</div>
    <div class="aa-brokers">${brokers.map((b) => `<button type="button" data-b="${b}" class="aa-bk${b === broker ? " on" : ""}"
      ${have.has(b) ? "" : `disabled title="No ${termName(b)} terminal is installed on this computer"`}>${LABEL[b] || b}${
      have.has(b) ? (SUB[b] ? `<small>${SUB[b]}</small>` : "") : "<small>not installed</small>"}</button>`).join("")}</div>
    <label class="aa-step" for="aa-name">2 · Name in the account list</label>
    <input id="aa-name" class="aa-in" maxlength="30" value="${esc(nextName(broker))}">
    <div class="aa-step">3 · What the desk may do</div>
    <label class="aa-opt"><input type="radio" name="aa-mode" value="ro" checked>
      <span><b>Monitor only</b> — positions, P&amp;L, journal and reports. Nothing can be traded or closed from the desk.</span></label>
    <label class="aa-opt"><input type="radio" name="aa-mode" value="rw">
      <span><b>Allow trading from the desk</b> — for demo accounts. Real-money trading stays blocked.</span></label>
    <div class="aa-note">The desk copies the ${"<b class=\"aa-bname\">" + esc(termName(broker)) + "</b>"} terminal for this account (about 300 MB, under a
      minute) and opens it. You then log in <b>in that MT5 window</b>, so the desk never sees your password.</div>
    <div class="aa-err" hidden></div>
    <div class="aa-foot"><button type="button" class="btn ghost aa-cancel">Cancel</button>
      <button type="button" class="btn aa-go"${have.size ? "" : " disabled"}>Add account</button></div></div>`;
  const name = body.querySelector("#aa-name");
  body.querySelectorAll(".aa-bk").forEach((b) => b.onclick = () => {
    const was = nextName(broker);
    broker = b.dataset.b;
    body.querySelectorAll(".aa-bk").forEach((x) => x.classList.toggle("on", x === b));
    body.querySelector(".aa-bname").textContent = termName(broker);
    if (!name.value.trim() || name.value === was) name.value = nextName(broker);
  });
  if (!have.size) body.querySelector(".aa-err").hidden = false, body.querySelector(".aa-err").textContent =
    "No Exness, Vantage or plain MetaTrader 5 terminal is installed on this computer. Install one from the broker's website (or metatrader5.com) first.";
  body.querySelector(".aa-go").onclick = async () => {
    const ro = body.querySelector("input[name=aa-mode]:checked").value === "ro";
    const err = body.querySelector(".aa-err");
    const formEl = body.querySelector(".aa-form"), wait = body.querySelector(".aa-wait");
    err.hidden = true;
    box.dataset.busy = "1";
    body.querySelector(".aa-wtxt").textContent = `Copying the ${termName(broker)} terminal and setting up the desk…`;
    formEl.hidden = true; wait.hidden = false;
    try {
      const r = await api.addAccount({ broker, name: name.value, read_only: ro });
      delete box.dataset.busy;
      body.innerHTML = `
        <div class="aa-ok">✅ <b>${esc(r.name)}</b> added${r.port ? ` (desk on port ${r.port})` : ""} —
          ${r.read_only ? "monitor-only" : "trading allowed, no real money"}.</div>
        <div class="aa-step">Now log in to the account</div>
        <ol class="aa-list">
          <li>A new <b>${esc(termName(r.broker))}</b> window has opened <b>on the PC</b> (check the taskbar).</li>
          ${r.broker === "MT5" ? `<li>If your broker's server isn't listed yet: <b>File → Open an Account</b>, type the broker's
            name (e.g. FundingPips), pick its server, choose <b>Connect with an existing trade account</b>.</li>` : ""}
          <li>In it: <b>File → Login to Trade Account</b>. Enter the account number, password and server, and tick
            <b>Save password</b>.</li>
          <li>${r.kit ? "Within about a minute the kit adds the desk; it then shows in the account drop-down."
            : `Pick <b>${esc(r.name)}</b> in the account drop-down. It says "terminal closed" until you are logged in, then connects by itself.`}</li>
        </ol>
        <div class="aa-note">Its terminal: ${esc(r.terminal)}${r.bat ? `<br>It also starts with the other desks (start_all_desks.bat → ${esc(r.bat)}).` : ""}</div>
        <div class="aa-foot"><button type="button" class="btn aa-done">Done</button></div>`;
      body.querySelector(".aa-done").onclick = () => location.reload();
      toast(`${r.name} added — log in to it in the new MT5 window`, "ok");
    } catch (e) {
      delete box.dataset.busy;
      wait.hidden = true; formEl.hidden = false;           // back to the form, choices kept
      err.hidden = false; err.textContent = e.message;
    }
  };
}
// "- Remove an account": stops that desk and takes it out of the list. Its journal / reports are kept
// (moved to vantage-desk\removed\); the trading account itself is untouched. Deleting its MT5 terminal
// is a separate tick box, offered only for a copy "+ Add account" made.
// `list` = /api/accounts rows (names with login + DEMO/REAL), `viewing` = the account on screen.
export async function openRemoveAccount(list = [], viewing = null) {
  close();
  box = document.createElement("div");
  box.className = "aa-back";
  box.innerHTML = `<div class="aa-box" role="dialog" aria-modal="true" aria-labelledby="aa-h">
    <div class="aa-head"><b id="aa-h">Remove an account</b><button type="button" class="aa-x" aria-label="Close">×</button></div>
    <div class="aa-body"><div class="empty-note">Loading the accounts…</div></div></div>`;
  document.body.appendChild(box);
  box.addEventListener("click", (e) => { if (e.target === box || e.target.closest(".aa-x, .aa-cancel")) close(); });
  const body = box.querySelector(".aa-body");
  let info;
  try { info = await api.removable(); } catch (e) { body.innerHTML = `<div class="aa-err">${esc(e.message)}</div>`; return; }
  const accs = info.accounts || [];
  if (!accs.length) { body.innerHTML = `<div class="empty-note">There is no other account to remove.</div>`; return; }
  const label = (a) => (list.find((x) => x.id === a.id) || {}).name || a.name;
  const state = (a) => {
    const r = list.find((x) => x.id === a.id);
    return !r ? "" : r.online ? "connected" : r.desk_up ? "terminal closed" : "desk not running";
  };
  let pick = accs.find((a) => a.id === viewing && !a.blocked)?.id || null;
  body.innerHTML = `<div class="aa-wait" hidden><span class="aa-spin"></span><span class="aa-wtxt"></span>
      <small>up to half a minute</small></div><div class="aa-form">
    <div class="aa-step">Which account</div>
    <div class="aa-accs">${accs.map((a) => `<label class="aa-opt aa-acc${a.blocked ? " blk" : ""}"
      ${a.blocked ? `title="${esc(a.blocked)}"` : ""}><input type="radio" name="aa-rm" value="${esc(a.id)}"
      ${a.id === pick ? "checked" : ""}${a.blocked ? " disabled" : ""}><span><b>${esc(label(a))}</b>
      <small>port ${a.port} · ${esc(state(a))}${a.blocked ? " · can't remove now" : ""}</small></span></label>`).join("")}</div>
    <div class="aa-sel"></div>
    <div class="aa-err" hidden></div>
    <div class="aa-foot"><button type="button" class="btn ghost aa-cancel">Cancel</button>
      <button type="button" class="btn aa-rm" disabled>Remove</button></div></div>`;
  const sel = body.querySelector(".aa-sel"), go = body.querySelector(".aa-rm");
  const cur = () => accs.find((a) => a.id === pick);
  const paint = () => {
    const a = cur();
    if (!a) { sel.innerHTML = ""; go.disabled = true; go.textContent = "Remove"; return; }
    const nm = esc(a.name);
    sel.innerHTML = `<div class="aa-step">What happens</div><ul class="aa-what">
        <li>Its desk stops and <b>${nm}</b> leaves the account list (and no longer starts with the others).</li>
        <li>Its journal and reports are <b>kept</b>, moved to <span class="aa-path">vantage-desk\\removed\\</span>.</li>
        <li>The trading account itself is untouched: <b>open trades stay open</b> at the broker.</li></ul>
      ${a.terminal_copy ? `<label class="aa-opt aa-del"><input type="checkbox" class="aa-delt">
        <span><b>Also delete its MT5 terminal copy</b> (${a.terminal_mb} MB) — closes that MT5 window and deletes
        <span class="aa-path">${esc(a.terminal.replace(/\\terminal64\.exe$/i, ""))}</span>. Can't be undone; adding the
        account again means logging in again.</span></label>`
        : a.terminal ? `<div class="aa-note">Its MT5 terminal is left alone (<span class="aa-path">${esc(a.terminal)}</span>).</div>` : ""}`;
    const upd = () => {
      const del = sel.querySelector(".aa-delt")?.checked;
      go.textContent = `Remove ${a.name}${del ? " + delete its terminal" : ""}`;
    };
    sel.querySelector(".aa-delt")?.addEventListener("change", upd);
    upd();
    go.disabled = false;
  };
  body.querySelectorAll("input[name=aa-rm]").forEach((r) => r.onchange = () => { pick = r.value; paint(); });
  paint();
  go.onclick = async () => {
    const a = cur();
    if (!a) return;
    const del = !!sel.querySelector(".aa-delt")?.checked;
    const err = body.querySelector(".aa-err");
    const formEl = body.querySelector(".aa-form"), wait = body.querySelector(".aa-wait");
    err.hidden = true;
    box.dataset.busy = "1";
    body.querySelector(".aa-wtxt").textContent = `Stopping the ${a.name} desk${del ? " and deleting its terminal" : ""}…`;
    formEl.hidden = true; wait.hidden = false;
    try {
      const r = await api.removeAccount(a.id, { delete_terminal: del });
      delete box.dataset.busy;
      try { if (sessionStorage.getItem("vd.acct") === a.id) sessionStorage.setItem("vd.acct", "self"); } catch { /* private mode */ }
      body.innerHTML = `<div class="aa-ok">🗑 <b>${esc(r.name)}</b> removed from the desk.</div>
        <ul class="aa-what">
          <li>Its journal and reports are kept in <span class="aa-path">${esc(r.archive)}</span>.</li>
          ${r.terminal_deleted ? "<li>Its MT5 terminal copy is deleted.</li>"
            : r.terminal_left ? `<li>Its MT5 terminal copy could not be deleted (still open?). Close that MT5 window and delete
              <span class="aa-path">${esc((r.terminal || "").replace(/\\terminal64\.exe$/i, ""))}</span> by hand.</li>` : ""}
          <li>The trading account itself was not touched.</li></ul>
        <div class="aa-foot"><button type="button" class="btn aa-done">Done</button></div>`;
      body.querySelector(".aa-done").onclick = () => location.reload();
      toast(`${r.name} removed`, "ok");
    } catch (e) {
      delete box.dataset.busy;
      wait.hidden = true; formEl.hidden = false;
      err.hidden = false; err.textContent = e.message;
    }
  };
}

document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
