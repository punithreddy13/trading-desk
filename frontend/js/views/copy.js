import { esc, toast } from "../util.js";
import { api, acctBase } from "../api.js";

let timer = null;
let viewEl = null;
let pickedSrc = null;          // source chosen in the drop-down but not applied yet

const when = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const STATUS = {
  open: ["Copied", "dash"], closed: ["Closed", ""], failed: ["Not copied", "loss"], new: ["…", ""],
  dryrun: ["Dry-run", "dash"], dryclosed: ["Dry-run closed", ""],
};

export function teardown() {
  clearInterval(timer);
  timer = null;
  viewEl = null;
}

function draw(el, d) {
  const on = !!d.config.enabled;
  const st = d.status || {};
  const recent = d.recent || [];
  const sources = d.sources || [];
  const cur = sources.find((s) => s.id === d.source_id);
  const srcName = cur ? cur.name : `desk ${d.source_id}`;
  const pick = pickedSrc ?? d.source_id;
  el.innerHTML = `
    <div class="card" data-copy-card>
      <div class="card-title">Copy trades from ${esc(srcName)} → this account <span class="cp-acct" id="cp-acct" style="margin-left:10px;padding:2px 8px;border-radius:6px;background:rgba(79,140,255,.15);color:#9db8ff;letter-spacing:0;text-transform:none">…</span></div>
      <p class="mut" style="margin:6px 0 14px">When ON, every <b>new</b> trade opened on the source account is opened here with the
        same lots, stop-loss and take-profit. If the source moves its stop or target, scales out, or closes, the copy does the same.
        Trades the source already holds when you switch it on are <b>not</b> copied.</p>
      <div class="row-acts" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <span class="src-badge ${on ? "win" : ""}" style="font-size:12px;padding:4px 12px">${on ? "ON" : "OFF"}</span>
        <label class="mut">Copy from
          <select id="cp-src" style="margin-left:6px">${sources.map((s) =>
            `<option value="${esc(s.id)}" ${s.id === pick ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select></label>
        ${on && pick !== d.source_id ? `<button class="btn primary" id="cp-apply">Switch source</button>` : ""}
        <label class="mut">Max lots per copy
          <input id="cp-max" type="number" min="0.01" step="0.01" value="${esc(d.config.max_lots ?? 2)}" style="width:90px;margin-left:6px"></label>
        <label class="mut"><input id="cp-dry" type="checkbox" ${d.config.dry_run !== false ? "checked" : ""} ${on ? "disabled" : ""}>
          Dry-run (time the copy, send <b>no</b> orders)</label>
        <button class="btn ${on ? "danger" : "primary"}" id="cp-toggle">${on ? "Turn OFF" : "Turn ON"}</button>
      </div>
      <div class="row-acts" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:12px">
        <span class="mut"><b>Exit delay</b> — when the source closes and the copy is not in profit, keep it open up to</span>
        <input id="cp-xdelay" type="number" min="0" max="900" step="5" value="${esc(d.config.exit_delay_sec ?? 0)}" style="width:70px">
        <span class="mut">sec, closing as soon as profit is above</span>
        <input id="cp-xmin" type="number" min="0" step="0.5" value="${esc(d.config.exit_min_profit ?? 0)}" style="width:70px">
        <span class="mut">· copy's stop sits</span>
        <input id="cp-xmargin" type="number" min="0" max="2" step="0.01" value="${esc(d.config.stop_margin_pct ?? 0.05)}" style="width:70px">
        <span class="mut" title="The two brokers quote prices that drift apart by several points, so a stop copied at exactly the same distance can get hit here while the source's survives. The source closing still closes the copy.">% wider than the source's ⓘ</span>
        <button class="btn" id="cp-xsave">Save</button>
        <span class="mut" style="font-size:12px">${Number(d.config.exit_delay_sec) > 0
          ? "On. The copied stop stays in place; when time runs out it closes at whatever the result is."
          : "Off (0 sec): copies close the moment the source closes."}</span>
      </div>
      <div class="stat-sub" style="margin-top:12px">
        Source desk: <b class="${d.source_online ? "pos" : "neg"}">${d.source_online ? "online" : "offline — start its desk"}</b>
        ${d.source_online ? ` · on account <b>${esc(d.source_account || "?")}</b>` : ""}
        ${d.source_positions != null ? ` · ${d.source_positions} open there` : ""}
        · Status: ${esc(st.msg || "—")}</div>
      ${on && d.source_online && !d.source_confirmed ? `<div class="banner warning" style="margin-top:10px">
        Copying is <b>paused</b>: the source desk is on account <b>${esc(d.source_account || "?")}</b>, which is not the
        account confirmed when copy was turned on. Nothing is copied or closed until you turn copy OFF and ON again —
        doing that confirms <b>${esc(d.source_account || "?")}</b> as the account to copy from.</div>` : ""}
    </div>
    <div class="card" style="margin-top:14px">
      <div class="card-title">Recent copies</div>
      ${recent.length ? `<div class="table-wrap"><table>
        <thead><tr><th>Time</th><th>Symbol</th><th>Side</th><th>Lots</th><th>Source #</th><th>Copy #</th><th>Status</th><th>Note</th></tr></thead>
        <tbody>${recent.map((r) => {
          const [label, cls] = STATUS[r.status] || [r.status, ""];
          return `<tr><td class="mut">${when(r.ts)}</td><td><b>${esc(r.symbol || "")}</b></td>
            <td>${r.side ? `<span class="side-badge ${r.side}">${r.side}</span>` : ""}</td>
            <td class="mono">${r.volume ?? ""}</td><td class="mono">${r.src_ticket}</td>
            <td class="mono">${r.dst_ticket ?? "—"}</td>
            <td><span class="src-badge ${cls}">${label}</span></td><td class="mut">${esc(r.note || "")}</td></tr>`;
        }).join("")}</tbody></table></div>` : `<div class="empty-note">Nothing copied yet.</div>`}
    </div>`;

  el.querySelector("#cp-toggle").onclick = async (ev) => {
    const btn = ev.currentTarget;
    const turningOn = !on;
    const dry = el.querySelector("#cp-dry").checked;
    if (turningOn && !dry && !confirm("Turn ON LIVE copy trading?\n\nNew trades on " + (sources.find((s) => s.id === pick)?.name || "the source") + " will be opened on THIS account automatically, " +
      "with the same lots, stop-loss and take-profit. This account may be REAL money.")) return;
    btn.disabled = true;
    try {
      const body = { enabled: turningOn, max_lots: Number(el.querySelector("#cp-max").value) || 2,
        dry_run: turningOn ? dry : (d.config.dry_run !== false), source_id: pick };
      const res = await fetch(acctBase + "/api/copy", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const j = await res.json();
      if (!res.ok) throw new Error(j.detail || res.statusText);
      toast(turningOn ? "Copy trading ON" : "Copy trading OFF");
      pickedSrc = null;
      draw(el, j);
    } catch (e) {
      toast(e.message, "danger");
      btn.disabled = false;
    }
  };

  // Lot cap saves by itself (Enter or leaving the box), copy ON or OFF; no off/on cycle needed.
  const maxIn = el.querySelector("#cp-max");
  maxIn.onchange = async () => {
    const v = Number(maxIn.value);
    if (!(v > 0 && v <= 50)) { toast("Max lots must be between 0.01 and 50", "danger"); return; }
    if (v === Number(d.config.max_lots)) return;
    try {
      const res = await fetch(acctBase + "/api/copy/exit", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exit_delay_sec: Number(d.config.exit_delay_sec) || 0,
          exit_min_profit: Number(d.config.exit_min_profit) || 0,
          stop_margin_pct: d.config.stop_margin_pct ?? null, max_lots: v }) });
      const j = await res.json();
      if (!res.ok) throw new Error(j.detail || res.statusText);
      toast(`Max lots per copy: ${j.config.max_lots}`);
      draw(el, j);
    } catch (e) { toast(e.message, "danger"); }
  };
  maxIn.onkeydown = (e) => { if (e.key === "Enter") maxIn.blur(); };

  el.querySelector("#cp-xsave").onclick = async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      const res = await fetch(acctBase + "/api/copy/exit", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exit_delay_sec: Number(el.querySelector("#cp-xdelay").value) || 0,
          exit_min_profit: Number(el.querySelector("#cp-xmin").value) || 0,
          stop_margin_pct: Number(el.querySelector("#cp-xmargin").value) || 0,
          max_lots: Number(el.querySelector("#cp-max").value) || undefined }) });
      const j = await res.json();
      if (!res.ok) throw new Error(j.detail || res.statusText);
      toast(j.config.exit_delay_sec > 0 ? `Exit delay: up to ${j.config.exit_delay_sec}s` : "Exit delay off");
      draw(el, j);
    } catch (e) { toast(e.message, "danger"); btn.disabled = false; }
  };

  el.querySelector("#cp-src").onchange = (ev) => {
    pickedSrc = ev.target.value === d.source_id ? null : ev.target.value;
    draw(el, d);
  };
  const apply = el.querySelector("#cp-apply");
  if (apply) apply.onclick = async () => {
    const name = sources.find((s) => s.id === pick)?.name || pick;
    if (!confirm(`Copy from ${name} instead of ${srcName}?

Only NEW trades on ${name} are copied; ` +
        `what it holds right now is not.${d.config.dry_run === false ? " This sends LIVE orders on this account." : ""}`)) return;
    apply.disabled = true;
    try {
      const res = await fetch(acctBase + "/api/copy", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: true, max_lots: Number(el.querySelector("#cp-max").value) || 2,
          dry_run: d.config.dry_run !== false, source_id: pick }) });
      const j = await res.json();
      if (!res.ok) throw new Error(j.detail || res.statusText);
      pickedSrc = null;
      toast(`Now copying from ${name}`);
      draw(el, j);
    } catch (e) { toast(e.message, "danger"); apply.disabled = false; }
  };
}

async function load() {
  if (!viewEl) return;
  const focused = ["#cp-max", "#cp-src", "#cp-xdelay", "#cp-xmin", "#cp-xmargin"]
    .map((q) => viewEl.querySelector(q)).includes(document.activeElement);
  try {
    const d = await fetch(acctBase + "/api/copy").then((r) => r.json());
    if (!focused) draw(viewEl, d);
  } catch { /* backend busy; try next tick */ }
}

async function labelAcct() {
  try {
    const list = await api.accounts();
    const id = acctBase ? acctBase.split("/").pop() : null;
    const me = list.find((a) => (id ? a.id === id : a.me)) || list[0];
    const n = viewEl && viewEl.querySelector("#cp-acct");
    if (n && me) n.textContent = "Switch controls: " + me.name;
  } catch { /* label is cosmetic */ }
}

export async function render(el) {
  teardown();
  viewEl = el;
  await load();
  labelAcct();
  timer = setInterval(() => { load().then(labelAcct); }, 3000);
}
