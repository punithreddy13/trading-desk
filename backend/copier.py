"""Copy trader: mirrors the track-only account (accounts.json id, default "2") onto
this desk's account.

Safety, in the order the checks run:
  * Off by default. Turning it on records the source's CURRENT positions as
    skipped, so only trades opened afterwards are copied (no chasing).
  * Never acts on a failed or empty-looking read of the source: a closed copy is
    only ever triggered by a successful read that no longer lists the ticket.
  * Same live-account guard, kill switch, lot cap and stop-loss rule as a
    hand-placed trade from this dashboard.
  * Every source ticket is tried once. Only a refusal that never reached the broker (no
    connection, terminal still starting: no symbol/price yet) is retried, for RETRY_SEC, then
    logged as failed. Nothing is ever retried in an endless loop.

Mapping src ticket -> copy ticket is stored in copy_map so a restart neither
duplicates nor orphans a copy.
"""
import json
import re
import threading
from pathlib import Path
import time
import urllib.request

from . import database as db
from . import killswitch as ks
from . import mt5_client as mt5c
from . import risk as riskmod
from . import stats

POLL_SEC = 1.5
EPS = 1e-9
offset_fn = None      # set by main: broker clock minus UTC in hours (for copy-delay timing)
RETRY_SEC = 60        # how long a copy refused for "no connection" is retried
_TAG_RE = re.compile(r"^copy:(\d+)$")


def _copy_tag(pos):
    """'copy:<source ticket>' if this position carries the copier's comment, else ''."""
    c = (pos.get("comment") or "").strip()
    return c if _TAG_RE.match(c) else ""


def _not_sent(msg):
    """True when the refusal means the order never reached the broker, so retrying can't
    duplicate it. 10031 = no connection to the trade server; 'no tick data' = place_order found
    no price and stopped before sending. (10012 'Request timeout' is NOT here: that order may
    still have been executed.)"""
    return "retcode 10031" in msg or msg == "MT5 not connected" or msg.startswith("no tick data")


def _port(source_id):
    try:
        cfg = json.loads((Path(__file__).resolve().parent.parent / "accounts.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    for a in cfg:
        if str(a.get("id")) == str(source_id):
            return int(a["port"])
    return None


def fetch_source_full(source_id):
    """(positions, source account dict) or (None, None) when the read failed."""
    port = _port(source_id)
    if port is None:
        return None, None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        pos = data.get("positions")
        return (pos if isinstance(pos, list) else None), (data.get("account") or {})
    except Exception:
        return None, None


def fetch_source(source_id):
    """Source positions, or None when the read failed (never treat that as 'flat')."""
    return fetch_source_full(source_id)[0]


_sym_map = {}


def price_offset(src_pos, local_symbol_name):
    """How far THIS broker's quote sits from the source broker's, for the position's side.
    Two brokers can price the same market tens of points apart (BTC: Exness 75,782 vs
    Vantage 75,878), so a stop is copied as a DISTANCE from the market, not a raw price:
    the source's 75,784.9 stop on a sell would sit below Vantage's ask and be refused."""
    info = mt5c.symbol_info(local_symbol_name) or {}
    here = info.get("bid") if src_pos.get("side") == "buy" else info.get("ask")
    there = src_pos.get("price_current")
    if not here or not there:
        return 0.0
    return float(here) - float(there)


def shift(level, off, digits=None):
    if not level:
        return 0.0
    v = float(level) + off
    return round(v, digits) if digits is not None else v


DEFAULT_STOP_MARGIN_PCT = 0.05


def widen(side, sl, tp, price, cfg, digits=None):
    """Push the copy's stop and target a little FURTHER from price than the source's.
    The gap between the two brokers' quotes wanders by +-10 points on BTC, so a stop copied at
    the exact same distance gets hit here while the source's survives (seen 2026-11-07: 9 sells
    and 3 buys stopped out on Main only). The source closing is what closes the copy; the copy's
    own stop is the safety net for when the source desk is unreachable."""
    pct = cfg.get("stop_margin_pct")
    pct = DEFAULT_STOP_MARGIN_PCT if pct is None else float(pct)
    m = abs(float(price or 0)) * pct / 100.0
    if not m:
        return sl, tp
    sgn = 1 if side == "buy" else -1                 # buy: stop below, target above
    r = (lambda v: round(v, digits)) if digits is not None else (lambda v: v)
    return (r(sl - sgn * m) if sl else sl), (r(tp + sgn * m) if tp else tp)


def locked_stop(side, sl, src_entry, dst_entry, digits=None):
    """The copy's stop when the SOURCE's stop is at or past its own entry on the profit side
    (breakeven / "c2c", or a locked profit), else None.

    Such a stop is about the trade's own entry, not a chart level, so it is copied as the
    same distance from the COPY's entry: source BE at its 3982.79 entry -> copy BE at its
    own 3983.21 entry. Copied as a price (+ the quote gap + the safety margin) it landed
    $3.20 below the copy's entry on 2026-11-11 - a "breakeven" that still loses."""
    if not sl or not src_entry or not dst_entry:
        return None
    tol = 10 ** -(digits or 5)
    locked = sl >= src_entry - tol if side == "buy" else sl <= src_entry + tol
    if not locked:
        return None
    v = float(dst_entry) + (float(sl) - float(src_entry))
    return round(v, digits) if digits is not None else v


def _live(sym):
    """True when this terminal lists the symbol AND has a current price for it."""
    try:
        info = mt5c.symbol_info(sym)
    except Exception:
        return False
    return bool(info and info.get("bid"))


def local_symbol(src_symbol):
    """This broker's name for a source symbol. XAUUSD -> XAUUSD+ on Vantage.

    Only a name with a live price here is remembered. 2026-11-05: a lookup made while the MT5
    terminal was still starting fell back to the source's own spelling (XAUUSD), that answer was
    cached for good, and the copy was refused "no tick data for XAUUSD". An unconfirmed answer
    is now returned uncached, so the next attempt looks again."""
    hit = _sym_map.get(src_symbol)
    if hit:
        return hit
    from . import market
    try:
        cands = [market.resolve_symbol(src_symbol) or src_symbol]
    except Exception:
        cands = [src_symbol]
    try:
        cands += [c for c in mt5c.broker_variants([src_symbol]) if c not in cands]
    except Exception:
        pass
    for c in cands:
        if _live(c):
            _sym_map[src_symbol] = c
            return c
    return cands[0]


def source_label(acct):
    if not acct or not acct.get("login"):
        return "unknown account"
    return f"{acct.get('login')} ({acct.get('server') or '?'})"


# ---- persistence --------------------------------------------------------
def _rows():
    with db._lock:
        cur = db.connect().execute(
            "SELECT src_ticket,dst_ticket,symbol,side,src_volume,ratio,status,note,ts FROM copy_map")
        return {r[0]: {"src_ticket": r[0], "dst_ticket": r[1], "symbol": r[2], "side": r[3],
                       "src_volume": r[4], "ratio": r[5], "status": r[6], "note": r[7], "ts": r[8]}
                for r in cur.fetchall()}


def _put(src_ticket, **f):
    cols = ["dst_ticket", "symbol", "side", "src_volume", "ratio", "status", "note"]
    with db._lock:
        c = db.connect()
        c.execute("INSERT OR IGNORE INTO copy_map(src_ticket, ts, status) VALUES(?,?, 'new')",
                  (src_ticket, time.time()))
        for k, v in f.items():
            assert k in cols
            c.execute(f"UPDATE copy_map SET {k}=? WHERE src_ticket=?", (v, src_ticket))
        c.commit()


def recent(limit=30):
    with db._lock:
        cur = db.connect().execute(
            "SELECT src_ticket,dst_ticket,symbol,side,src_volume,status,note,ts FROM copy_map "
            "WHERE status!='skipped' ORDER BY ts DESC LIMIT ?", (limit,))
        return [{"src_ticket": r[0], "dst_ticket": r[1], "symbol": r[2], "side": r[3],
                 "volume": r[4], "status": r[5], "note": r[6], "ts": r[7]} for r in cur.fetchall()]


def baseline(source_id):
    """On enable: mark everything the source already holds as skipped. Returns the source
    account dict (confirmed as THE copy source), or None if unreadable."""
    src, acct = fetch_source_full(source_id)
    if src is None or not (acct or {}).get("login"):
        return None
    rows = _rows()
    for p in src:
        if p["ticket"] not in rows:
            _put(p["ticket"], symbol=p["symbol"], side=p["side"], src_volume=p["volume"],
                 status="skipped", note="open before copying was turned on")
    return acct


class Copier:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._warned = set()
        self._bad_stops = set()
        self._applied = {}      # src ticket -> (src sl, src tp) last copied, so a stop is moved once per change
        self._linger = {}       # src ticket -> when the source closed while the copy waits for profit
        self._retry = {}        # src ticket -> first "not sent" refusal time (retried for RETRY_SEC)
        self._retry_logged = {}
        self._orphan_seen = set()   # orphans reported in dry-run, so they're logged once
        self._orphan_fail = {}      # orphan ticket -> last failed close (retried after 60 s)
        self._loss_at = 0.0         # daily-loss check: when last read, and what it said
        self._loss_lock = None      # None = trading allowed, str = why new copies wait
        self._loss_known = False
        self.last = {"ok": None, "at": None, "msg": "off"}

    def _daily_loss_lock(self, settings):
        """Why NEW copies must not open (this desk's daily loss limit is hit), else None.

        Uses the desk's own rule and math (risk.today_state: today's realized + floating,
        in the account's currency) so the copier stops at the same moment the Risk Rules
        page says "no new trades". Read at most every 15 s, and only when a copy is about
        to open. A failed MT5 read keeps the last answer (a blip must not lift the lock);
        with no answer yet it returns "unknown" and the copy waits for the next tick."""
        rules = settings.get("risk") or {}
        limit = float(rules.get("max_daily_loss") or 0)
        if limit <= 0 or not rules.get("block_after_daily_loss", True):
            return None
        now = time.time()
        if self._loss_known and now - self._loss_at < 15:
            return self._loss_lock
        deals, positions = stats.fetch_deals(3), mt5c.positions()
        if deals is None or positions is None:
            return self._loss_lock if self._loss_known else "unknown"
        state = riskmod.today_state(stats.daily_buckets(deals), positions, settings)
        self._loss_lock = (f"daily loss limit hit ({state['daily_total']:+.2f} today vs "
                           f"-{limit:.2f}) - no new copies while today is past the limit"
                           if state["loss_limit_hit"] else None)
        self._loss_known, self._loss_at = True, now
        return self._loss_lock

    def start(self):
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _warn(self, code, msg, **kw):
        if code in self._warned:
            return
        self._warned.add(code)
        db.log_event("copy_warn", msg, severity="warning", **kw)

    def _run(self):
        while not self._stop.wait(POLL_SEC):
            try:
                self._tick()
            except Exception as e:  # never let one bad tick kill the loop
                self.last = {"ok": False, "at": time.time(), "msg": f"error: {e}"}

    # ---- one pass ---------------------------------------------------------
    def _tick(self):
        s = db.get_settings()
        cfg = s.get("copy") or {}
        enabled = bool(cfg.get("enabled"))
        # OFF = pause: no NEW copies, but trades already copied keep being managed (stop/target
        # moves, scale-outs, close with the source) until they are closed.
        if not enabled and not any(r["status"] in ("open", "dryrun") for r in _rows().values()):
            self.last = {"ok": None, "at": time.time(), "msg": "off"}
            return
        src, src_acct = fetch_source_full(cfg.get("source_id", "2"))
        if src is None:
            self.last = {"ok": False, "at": time.time(), "msg": "source desk unreachable — waiting"}
            return
        # The source desk's terminal can be switched to a DIFFERENT account (another broker,
        # a prop account...). Its trades must not be copied, and its tickets "vanishing" must
        # not close our copies. Copy only from the account confirmed when copy was turned on.
        want = cfg.get("source_login")
        have = (src_acct or {}).get("login")
        if not have:
            self.last = {"ok": False, "at": time.time(), "msg": "source account not readable — waiting"}
            return
        if not want or int(want) != int(have):
            why = (f"source desk is now on {source_label(src_acct)}, not the confirmed "
                   f"{want}" if want else
                   f"source account {source_label(src_acct)} not confirmed yet")
            self.last = {"ok": False, "at": time.time(),
                         "msg": f"PAUSED: {why} — turn Copy off and on again to copy from it"}
            self._warn(f"copy_src_{have}", f"Copy trading paused: {why}. Nothing is copied or closed "
                       f"until you turn copy off and on again (that confirms the source account).")
            return
        account = mt5c.account()
        if account is None:
            self.last = {"ok": False, "at": time.time(), "msg": "MT5 not connected"}
            return
        self._seen_at = time.time()
        dry = bool(cfg.get("dry_run"))
        guard = None if dry else riskmod.live_guard(account)   # dry-run never sends an order
        if guard:
            self.last = {"ok": False, "at": time.time(), "msg": "blocked: real account"}
            self._warn("copy_live_guard", f"Copy trading paused: {guard}")
            return
        mine = mt5c.positions()
        if mine is None:
            return
        mine_by = {p["ticket"]: p for p in mine}
        src_by = {p["ticket"]: p for p in src}
        rows = _rows()
        if self._orphans(mine, mine_by, src_by, rows, dry):
            rows = _rows()

        if enabled:
            for t, p in src_by.items():
                if t not in rows:
                    self._open(t, p, cfg, s)
        for t, row in rows.items():
            if row["status"] == "open":
                self._follow(t, row, src_by.get(t), mine_by.get(row["dst_ticket"]), cfg)
            elif row["status"] == "dryrun" and t not in src_by:
                _put(t, status="dryclosed", note=(row["note"] or "") + " · source closed (copy would close)")
                db.log_event("copy_dry_close", f"[dry-run] Source #{t} closed -> a live copy would close now",
                             severity="info", symbol=row["symbol"])
        n_open = sum(1 for r in rows.values() if r['status'] in ('open', 'dryrun'))
        self.last = {"ok": True, "at": time.time(), "dry_run": dry,
                     "msg": (f"{'DRY-RUN: ' if dry else ''}watching {len(src_by)} source / {n_open} copied"
                             if enabled else f"PAUSED: no new copies, still managing {n_open} open copied trade(s)")}

    def _orphans(self, mine, mine_by, src_by, rows, dry):
        """Positions carrying our 'copy:<source ticket>' comment that no open row tracks.
        Source trade still open -> re-attach it (it is followed again from now on).
        Source already closed, or it's a second copy of a tracked trade -> close it, the same
        thing the copier would have done had it been tracking it. Only runs after a successful
        read of the source, so an unreachable source never looks 'closed'."""
        changed = False
        now = time.time()
        tracked = {r["dst_ticket"] for r in rows.values() if r["status"] == "open" and r["dst_ticket"]}
        for q in mine:
            tag = _copy_tag(q)
            if not tag or q["magic"] != db.DASHBOARD_MAGIC or q["ticket"] in tracked:
                continue
            t = int(tag.split(":", 1)[1])
            row, s = rows.get(t), src_by.get(t)
            if row and row["status"] == "open" and row["dst_ticket"] in mine_by:
                what = f"a second copy of source #{t} (#{row['dst_ticket']} is the tracked one)"
            elif s is not None:
                src_lots = float(s["volume"])
                _put(t, dst_ticket=q["ticket"], symbol=s["symbol"], side=s["side"], src_volume=src_lots,
                     ratio=q["volume"] / src_lots if src_lots else 1.0, status="open",
                     note="re-attached: the position was not listed in time after the order")
                db.log_event("copy_reattach", f"Source #{t}: copy #{q['ticket']} ({q['side']} {q['volume']} "
                             f"{q['symbol']}) was untracked — re-attached, it follows the source again",
                             severity="warning", symbol=q["symbol"])
                changed = True
                continue
            else:
                what = f"an untracked copy whose source #{t} has already closed"
            if dry:
                if q["ticket"] not in self._orphan_seen:
                    self._orphan_seen.add(q["ticket"])
                    db.log_event("copy_orphan", f"Copy #{q['ticket']} is {what}; dry-run, so it is left open",
                                 severity="warning", symbol=q["symbol"])
                continue
            if now - self._orphan_fail.get(q["ticket"], 0) < 60:
                continue
            pnl = float(q.get("profit") or 0) + float(q.get("swap") or 0)
            ok, msg, _ = mt5c.close_position(q["ticket"], comment="copy-close")
            if ok:
                if not (row and row["status"] == "open"):
                    _put(t, dst_ticket=q["ticket"], symbol=q["symbol"], side=q["side"], status="closed",
                         note=f"untracked copy closed: source had closed ({pnl:+.2f})")
            else:
                self._orphan_fail[q["ticket"]] = now
            db.log_event("copy_orphan_close" if ok else "copy_orphan_close_failed",
                         f"Copy #{q['ticket']} ({q['side']} {q['volume']} {q['symbol']}) was {what} -> "
                         f"{'closed' if ok else 'close FAILED'} at {pnl:+.2f}: {msg}",
                         severity="warning" if ok else "danger", symbol=q["symbol"])
            changed = True
        return changed

    def _skip(self, t, p, why, sev="warning"):
        _put(t, symbol=p["symbol"], side=p["side"], src_volume=p["volume"], status="failed", note=why)
        db.log_event("copy_skipped", f"Not copied: {p['side']} {p['volume']} {p['symbol']} — {why}",
                     severity=sev, symbol=p["symbol"], details={"src_ticket": t})

    def _not_sent_retry(self, t, p, lots, msg):
        """The order never reached the broker: safe to try again on the next passes, for up to
        RETRY_SEC; after that it is logged as failed (never an endless retry loop)."""
        first = self._retry.setdefault(t, time.time())
        if time.time() - first < RETRY_SEC:
            if not self._retry_logged.get(t):
                self._retry_logged[t] = True
                db.log_event("copy_retry", f"Source #{t}: {p['side']} {lots} {p['symbol']} not sent ({msg}) "
                             f"— retrying for up to {RETRY_SEC}s", severity="warning", symbol=p["symbol"])
            return
        self._retry.pop(t, None)
        return self._skip(t, p, f"not sent for {RETRY_SEC}s: {msg}", sev="danger")

    def _src_age(self, p):
        """Seconds since the source trade opened (broker stamp minus broker offset), or None."""
        try:
            off = offset_fn() if offset_fn else None
            if off is None or not p.get("time"):
                return None
            return time.time() - (float(p["time"]) - off * 3600)
        except Exception:
            return None

    def _open(self, t, p, cfg, settings):
        lots = float(p["volume"])
        age = self._src_age(p)
        seen = f"seen {age:.1f}s after the source opened" if age is not None and -5 < age < 600 else "seen"
        if cfg.get("dry_run"):                # measure only: nothing is sent to the broker
            _put(t, symbol=p["symbol"], side=p["side"], src_volume=lots, status="dryrun",
                 note=f"dry-run: {seen}")
            db.log_event("copy_dry_open", f"[dry-run] {p['side']} {lots} {p['symbol']} on source #{t} {seen}",
                         severity="info", symbol=p["symbol"], details={"src_ticket": t})
            return
        if ks.is_active():
            return self._skip(t, p, "kill switch is active")
        lock = self._daily_loss_lock(settings)
        if lock == "unknown":
            return                            # today's P&L not readable yet: retry next tick
        if lock:
            return self._skip(t, p, lock)
        cap = float(cfg.get("max_lots") or 0)
        if cap <= 0:
            return self._skip(t, p, "copy cap is 0 lots")
        capped = lots > cap
        if capped:                            # over the cap: still copy, just at the cap
            lots = round(cap, 2)
        # Mirror-everything: a source trade without a stop-loss is copied as it is.
        t0 = time.time()
        # the source may be another broker: XAUUSD there can be XAUUSD+ here
        sym = local_symbol(p["symbol"])
        info = mt5c.symbol_info(sym)
        if not info or not info.get("bid"):
            # nothing sent: right after the terminal starts it can list no symbols / no prices yet
            return self._not_sent_retry(t, p, lots, f"{p['symbol']} has no match on this broker" if not info
                                        else f"no tick data for {sym}")
        # stops travel as a distance from the market (brokers quote the same symbol differently)
        off = price_offset(p, sym)
        sl0 = shift(p.get("sl"), off, info.get("digits"))
        tp0 = shift(p.get("tp"), off, info.get("digits"))
        sl0, tp0 = widen(p["side"], sl0, tp0, info.get("bid") or p.get("price_current"), cfg, info.get("digits"))
        ok, msg, det = mt5c.place_order(sym, p["side"], lots, sl=sl0, tp=tp0, magic=db.DASHBOARD_MAGIC,
                                        comment=f"copy:{t}")
        if not ok and (sl0 or tp0) and ("10016" in msg or "nvalid stops" in msg):
            # the stop is too tight for this broker right now: copy the trade anyway, naked, and
            # let _follow place the stop on the next source move rather than miss the trade
            db.log_event("copy_stops_failed", f"Source #{t}: stop {sl0 or '-'} / target {tp0 or '-'} refused "
                         f"on open ({msg}); copied without them", severity="warning", symbol=p["symbol"])
            ok, msg, det = mt5c.place_order(sym, p["side"], lots, magic=db.DASHBOARD_MAGIC, comment=f"copy:{t}")
        elif ok and (sl0 or tp0):
            self._applied[t] = (p.get("sl") or 0.0, p.get("tp") or 0.0)
        order_s = time.time() - t0
        age2 = self._src_age(p)
        timing = (f"filled {age2:.1f}s after source opened (order took {order_s:.2f}s)"
                  if age2 is not None and -5 < age2 < 600 else f"order took {order_s:.2f}s")
        if not ok:
            if _not_sent(msg):
                return self._not_sent_retry(t, p, lots, msg)
            self._retry.pop(t, None)
            return self._skip(t, p, f"broker refused: {msg}", sev="danger")
        self._retry.pop(t, None)
        # The fill's order ticket IS the new position's ticket on MT5. Look for it (the terminal
        # can take a moment to list it: 2026-11-07 a copy was "not found" 0.1 s after filling,
        # stayed untracked, and was left open when the source closed).
        want = (det or {}).get("order")
        dst = None
        for i in range(6):
            mine = mt5c.positions() or []
            taken = {r["dst_ticket"] for r in _rows().values() if r["dst_ticket"]}
            cand = [q for q in mine if q["ticket"] not in taken and q["symbol"] == sym
                    and q["side"] == p["side"] and q["magic"] == db.DASHBOARD_MAGIC]
            mark = ([q for q in cand if want and q["ticket"] == want]
                    or [q for q in cand if f"copy:{t}" == _copy_tag(q)]
                    # a broker that strips comments: any unlabelled copy of ours on that symbol/side
                    or [q for q in cand if not _copy_tag(q)])
            if mark:
                dst = max(mark, key=lambda q: q["time"])
                break
            time.sleep(0.4)
        if dst is None:
            # not listed yet: the orphan check in _tick re-attaches it by its copy:<ticket> comment
            return self._skip(t, p, f"order #{want} sent but the position was not listed yet — "
                                    f"will re-attach it by its comment", sev="warning")
        src_lots = float(p["volume"])
        _put(t, dst_ticket=dst["ticket"], symbol=p["symbol"], side=p["side"],
             src_volume=src_lots, ratio=dst["volume"] / src_lots if src_lots else 1.0, status="open",
             note=f"copied{f' at the {lots} cap (source {src_lots})' if capped else ''} · {timing}")
        db.log_event("copy_open", f"Copied {p['side']} {dst['volume']} {p['symbol']} "
                     f"(source #{t} -> #{dst['ticket']})", severity="info", symbol=p["symbol"],
                     details={"src_ticket": t, "dst_ticket": dst["ticket"]})

    def _follow(self, t, row, s, d, cfg):
        if d is None:                       # my copy is gone (closed by hand / by a rule / stopped)
            held = s is None and self._linger.pop(t, None) is not None
            _put(t, status="closed", note="copy closed on this account" +
                 (" (stopped out while holding for profit)" if held else ""))
            return
        if s is None:                       # the source closed it -> close the copy
            # Exit delay: a copy that is NOT in profit when the source closes may stay open up to
            # exit_delay_sec, closing the moment it reaches exit_min_profit. Its stop stays on the
            # broker the whole time; when the window runs out it closes whatever the result.
            delay = float(cfg.get("exit_delay_sec") or 0)
            want = float(cfg.get("exit_min_profit") or 0)
            pnl = float(d.get("profit") or 0) + float(d.get("swap") or 0)
            why = "closed with the source"
            if delay > 0:
                first = t not in self._linger
                start = self._linger.setdefault(t, time.time())
                waited = time.time() - start
                if pnl <= want and waited < delay:
                    if first:
                        _put(t, note=f"source closed · holding up to {delay:.0f}s for profit")
                        db.log_event("copy_hold", f"Source #{t} closed with copy #{d['ticket']} at {pnl:+.2f} "
                                     f"-> holding up to {delay:.0f}s for > {want:.2f}", severity="info",
                                     symbol=d["symbol"])
                    return
                if not first:
                    why = (f"closed {waited:.0f}s after the source, in profit" if pnl > want
                           else f"closed after the {delay:.0f}s wait, not in profit")
            ok, msg, _ = mt5c.close_position(d["ticket"], comment="copy-close")
            if ok:
                self._linger.pop(t, None)
            _put(t, status="closed" if ok else "open",
                 note=f"{why} ({pnl:+.2f})" if ok else f"close failed: {msg}")
            db.log_event("copy_close" if ok else "copy_close_failed",
                         f"Source #{t} closed -> copy #{d['ticket']} {why} at {pnl:+.2f}: {msg}",
                         severity="info" if ok else "danger", symbol=d["symbol"])
            return
        ratio = row["ratio"] or 1.0
        if s["volume"] < row["src_volume"] - EPS:           # source scaled out
            target = s["volume"] * ratio
            cut = round(d["volume"] - target, 2)
            if cut > 0:
                ok, msg, _ = mt5c.close_partial(d["ticket"], cut)
                db.log_event("copy_partial" if ok else "copy_partial_failed",
                             f"Source #{t} scaled out -> copy #{d['ticket']}: {msg}",
                             severity="info" if ok else "warning", symbol=d["symbol"])
            _put(t, src_volume=s["volume"])
        sl, tp = s.get("sl") or 0.0, s.get("tp") or 0.0     # source moved its stops
        if (sl or tp) and self._applied.get(t) != (sl, tp):
            key = (t, sl, tp)
            if key not in self._bad_stops:
                # same distance from the market as on the source: both positions are the same
                # side, so their price_current is the same quote (bid for a buy, ask for a sell)
                off = (float(d.get("price_current") or 0) - float(s.get("price_current") or 0)
                       if d.get("price_current") and s.get("price_current") else 0.0)
                digits = (mt5c.symbol_info(d["symbol"]) or {}).get("digits")
                new_sl, new_tp = widen(d["side"], shift(sl, off, digits), shift(tp, off, digits),
                                       d.get("price_current"), cfg, digits)
                # breakeven / locked-profit stop: measured from the copy's own entry, no margin
                lk = locked_stop(d["side"], sl, s.get("price_open"), d.get("price_open"), digits)
                wide_sl = new_sl
                if lk is not None:
                    new_sl = lk
                same = ((not new_sl or abs(new_sl - (d.get("sl") or 0)) < 10 ** -(digits or 5)) and
                        (not new_tp or abs(new_tp - (d.get("tp") or 0)) < 10 ** -(digits or 5)))
                ok, msg = (True, "already there") if same else                     mt5c.modify_sltp(d["ticket"], sl=new_sl or None, tp=new_tp or None)[:2]
                if not ok and lk is not None and wide_sl and abs(wide_sl - (d.get("sl") or 0)) >= 10 ** -(digits or 5):
                    # the broker refused a stop that close to the market: fall back to the old,
                    # wider placement rather than leave the earlier (looser) stop in place
                    db.log_event("copy_stops_failed", f"Source #{t} breakeven stop: copy #{d['ticket']} "
                                 f"stop {new_sl} refused ({msg}); using {wide_sl} instead",
                                 severity="warning", symbol=d["symbol"])
                    lk, new_sl = None, wide_sl
                    ok, msg = mt5c.modify_sltp(d["ticket"], sl=new_sl or None, tp=new_tp or None)[:2]
                if ok:
                    self._applied[t] = (sl, tp)
                else:
                    self._bad_stops.add(key)    # don't hammer the broker with the same refusal
                if not same:
                    how = (f"breakeven/locked: {float(sl) - float(s['price_open']):+.2f} from each trade's "
                           f"own entry ({s['price_open']} / {d['price_open']})" if lk is not None
                           else f"broker price gap {off:+.2f}, +safety margin")
                    db.log_event("copy_stops" if ok else "copy_stops_failed",
                                 f"Source #{t} stop {sl or '-'} / target {tp or '-'} -> copy #{d['ticket']} "
                                 f"{new_sl or '-'} / {new_tp or '-'} ({how}): {msg}",
                                 severity="info" if ok else "warning", symbol=d["symbol"])


copier = Copier()
