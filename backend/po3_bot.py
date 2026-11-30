"""PO3 (daily-open Power of Three) signal bot for gold.

RESEARCH STATUS - read this before switching mode to "live".
---------------------------------------------------------------
The backtest in sol-scalper/po3-gold could NOT establish an edge for PO3 on gold.
The config this bot implements (variant B, daily-open reclaim, 3R) returned
+$71k/lot at PF 1.233 over 2024-07..2026-06 - but it failed both null tests:

    random timing, real direction -> 91.7th percentile, z=1.50, null itself +$31k
    real timing, random direction -> 81.3rd percentile, z=0.91, null itself +$28k

Both nulls are profitable on their own, which says the backtest P&L comes from the
payoff geometry (moderate stop, 3R target, London window on a high-vol instrument)
rather than from the accumulation/manipulation/distribution logic. At $0.50 of
slippage, 2024 and 2025 both turn negative and 100% of the result is 2026 H1.

Worse, the whole two-year result is ONE MONTH. March 2026 alone made +$72,016 (17
trades, 76.5% win) while every other month of 2026 H1 combined lost -$32,949. Gold
fell -12.8% that month in a straight line and the 3R targets kept filling. Remove
those 17 trades out of 366 and the backtest goes +$71,032 -> -$984, PF 1.233 ->
0.997. The top 3 trades are >90% of net in every single year.

So this ships in PAPER mode. It exists to answer one question with live data:
does the signal behave the way the backtest says it does? Arm it only if the
shadow record earns it. See po3-gold/FINDINGS.md.

The rules (identical to po3-gold/variants.py::variant_b)
--------------------------------------------------------
reference    : the 00:00 UTC daily open
manipulation : 01:00 -> manip_end UTC, price trades through the open,
               then CLOSES back across it (the reclaim)
entry        : open of the next M1 bar, in the reclaim direction
stop         : the sweep extreme, +/- sl_buf
target       : rr x risk
flat         : flat_hour UTC

Causality in live mode mirrors the backtest exactly: the forming bar is always
discarded, so a signal is only ever taken from a CLOSED bar, and entry happens on
the bar after the one that confirmed the reclaim.
"""
import threading
import time
from datetime import datetime, timezone, timedelta

from . import database as db
from . import killswitch as ks
from . import mt5_client as mt5c
from . import risk as riskmod
from . import stats

MAGIC = 568001                 # PO3 on the VANTAGE desk. prop-desk's PO3 is
                               # 565001; they attach to different terminals
                               # (FundingPips vs Vantage) so they trade
                               # different accounts, never the same one.
COMMENT = "po3-bot"
CONTRACT_OZ = 100.0            # XAUUSD: 1 lot = 100 oz


# ------------------------------------------------------------------ time helpers

MIN_SERVER_OFFSET_H = -12       # no broker runs further west than this
MAX_SERVER_OFFSET_H = 14        # ...nor further east


def server_offset_hours(symbol="XAUUSD"):
    """Broker server clock minus true UTC, in whole hours, or None if unknowable.

    MT5 hands back bar times as an epoch that decodes to the SERVER's wall clock,
    not UTC. FundingPips runs UTC+3, so a bar stamped 03:00 is really 00:00 UTC.
    The backtest was built on true UTC, so every window in this file would be
    three hours out if we trusted the raw stamps. Detected rather than hardcoded
    because brokers shift with DST.

    The detection compares the newest stamp against wall-clock now, which only
    holds WHILE THE MARKET IS TICKING. Over a weekend the newest data is Friday's
    close and the same arithmetic yields nonsense -- an observed -20 on a
    UTC+3 server. That is worse than useless here: `_tick` divides the bar-age
    guard by this number, and a negative offset makes Friday's bars look like
    they arrive from the future, so the market-closed check passes and the bot
    evaluates stale data. Anything outside a plausible broker range is therefore
    reported as None (= unknown), and the caller treats that as market-closed.
    """
    tick = mt5c.symbol_info(symbol)
    now = time.time()
    ts = None
    if tick and tick.get("time"):
        ts = tick["time"]
    else:
        bars = mt5c.rates(symbol, "M1", 2)
        if bars:
            ts = bars[-1]["time"] + 60
    if not ts:
        return None
    off = int(round((ts - now) / 3600.0))
    if off < MIN_SERVER_OFFSET_H or off > MAX_SERVER_OFFSET_H:
        return None
    return off


def utc_dt(server_epoch, offset_h):
    """A server-stamped bar time -> true UTC datetime."""
    return datetime.fromtimestamp(server_epoch, timezone.utc) - timedelta(hours=offset_h)


# ------------------------------------------------------------------ persistence

def _cfg():
    return db.get_settings().get("po3", {})


def record(**kw):
    cols = ("day", "mode", "symbol", "side", "lots", "entry_ts", "entry", "sl", "tp",
            "risk_price", "ticket", "status")
    vals = [kw.get(c) for c in cols]
    with db._lock:
        cur = db.connect().execute(
            "INSERT INTO po3_trades(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
            vals)
        db.connect().commit()
        return cur.lastrowid


def close_record(rid, exit_ts, exit_px, reason, pnl_per_lot, pnl_usd, r):
    with db._lock:
        db.connect().execute(
            "UPDATE po3_trades SET exit_ts=?, exit=?, reason=?, pnl_per_lot=?, "
            "pnl_usd=?, r=?, status='closed' WHERE id=?",
            (exit_ts, exit_px, reason, pnl_per_lot, pnl_usd, r, rid))
        db.connect().commit()


def get_trades(limit=200):
    with db._lock:
        cur = db.connect().execute(
            "SELECT id,day,mode,symbol,side,lots,entry_ts,entry,sl,tp,exit_ts,exit,"
            "reason,risk_price,pnl_per_lot,pnl_usd,r,ticket,status "
            "FROM po3_trades ORDER BY id DESC LIMIT ?", (limit,))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def open_trade():
    for t in get_trades(50):
        if t["status"] == "open":
            return t
    return None


# ------------------------------------------------------------------ the signal

def detect(bars, offset_h, cfg):
    """Run the variant-B rules over today's CLOSED M1 bars.

    Returns a dict describing the state so the UI can show the setup forming,
    not just the moment it fires.
    """
    manip_end = cfg.get("manip_end_utc", 9)
    sl_buf = cfg.get("sl_buf", 2.0)
    rr = cfg.get("rr", 3.0)

    # The UTC day is anchored on the NEWEST bar, not the oldest. The buffer runs
    # ~30h back, so its first bar belongs to yesterday; anchoring there would
    # evaluate the previous session and never find a 00:00 open.
    day_open = None
    today = utc_dt(bars[-1]["time"], offset_h).date()
    rows = []
    for b in bars:
        u = utc_dt(b["time"], offset_h)
        if u.date() == today:
            rows.append((u, b))
    if not rows:
        return {"state": "no_data"}

    # the 00:00 UTC bar is the reference; without it the day is unusable
    first_u, first_b = rows[0]
    if first_u.hour != 0:
        return {"state": "no_day_open", "detail":
                "first bar of the UTC day is %02d:%02d, not 00:00 - reference open unknown"
                % (first_u.hour, first_u.minute)}
    day_open = first_b["open"]

    window = [(u, b) for u, b in rows if 1 <= u.hour < manip_end]
    if len(window) < 5:
        return {"state": "waiting_window", "day_open": day_open,
                "detail": "manipulation window 01:00-%02d:00 UTC not open yet" % manip_end}

    swept = False
    side = None
    sext = None
    confirm_i = None
    for i, (u, b) in enumerate(window):
        if not swept:
            if b["low"] < day_open:
                swept, side, sext = True, "buy", b["low"]
            elif b["high"] > day_open:
                swept, side, sext = True, "sell", b["high"]
            continue
        if side == "buy":
            sext = min(sext, b["low"])
            if b["close"] > day_open:          # reclaimed -> the sweep was the fake
                confirm_i = i
                break
        else:
            sext = max(sext, b["high"])
            if b["close"] < day_open:
                confirm_i = i
                break

    if not swept:
        return {"state": "no_sweep", "day_open": day_open,
                "detail": "price has not traded through the daily open yet"}
    if confirm_i is None:
        return {"state": "swept_awaiting_reclaim", "day_open": day_open,
                "side_pending": side, "sweep_extreme": sext,
                "detail": "swept %s the open, waiting for a close back across it"
                          % ("below" if side == "buy" else "above")}
    if confirm_i >= len(window) - 1:
        return {"state": "confirmed_awaiting_bar", "day_open": day_open,
                "side_pending": side, "sweep_extreme": sext,
                "detail": "reclaim confirmed; entry is the next bar's open"}

    entry_u, entry_b = window[confirm_i + 1]
    entry = entry_b["open"]
    if side == "buy":
        sl = sext - sl_buf
        risk = entry - sl
        tp = entry + rr * risk
    else:
        sl = sext + sl_buf
        risk = sl - entry
        tp = entry - rr * risk
    if risk <= 0:
        return {"state": "invalid_risk", "day_open": day_open}

    return {"state": "signal", "day_open": day_open, "side": side,
            "entry": entry, "sl": sl, "tp": tp, "risk_price": risk,
            "sweep_extreme": sext, "entry_ts": entry_b["time"],
            "entry_utc": entry_u.isoformat()}


def walk_exit(bars_after, side, sl, tp, offset_h, flat_hour):
    """Same exit precedence as the backtest: stop before target, gaps at the open."""
    for b in bars_after:
        u = utc_dt(b["time"], offset_h)
        if u.hour >= flat_hour:
            return b["open"], "time", b["time"]
        if side == "buy":
            if b["open"] <= sl:
                return b["open"], "sl_gap", b["time"]
            if b["low"] <= sl:
                return sl, "sl", b["time"]
            if b["open"] >= tp:
                return b["open"], "tp_gap", b["time"]
            if b["high"] >= tp:
                return tp, "tp", b["time"]
        else:
            if b["open"] >= sl:
                return b["open"], "sl_gap", b["time"]
            if b["high"] >= sl:
                return sl, "sl", b["time"]
            if b["open"] <= tp:
                return b["open"], "tp_gap", b["time"]
            if b["low"] <= tp:
                return tp, "tp", b["time"]
    return None, None, None


# ------------------------------------------------------------------ sizing

def size_lots(symbol, side, entry, sl, risk_usd, max_lots):
    """Lots such that a full stop-out costs ~risk_usd.

    Uses order_calc_profit via mt5_client.calc_profit rather than tick_value:
    this server misreports trade_tick_value on gold by 100x, so anything derived
    from tick maths would be off by two orders of magnitude.
    """
    loss_1lot = mt5c.calc_profit(symbol, side, 1.0, entry, sl)
    if not loss_1lot or loss_1lot >= 0:
        # fall back to the contract-size identity if the server refuses the calc
        loss_1lot = -abs(entry - sl) * CONTRACT_OZ
    lots = risk_usd / abs(loss_1lot)
    lots = int(max(0.0, lots) * 100) / 100.0        # round DOWN to a 0.01 step
    return min(lots, max_lots)


# ------------------------------------------------------------------ the bot

class Po3Bot:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self.status = {"running": False, "last_poll": None, "signal": None,
                       "offset_h": None, "last_error": None, "blocked": None}
        self._last_offset_h = None

    # -- lifecycle -------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.status["running"] = True

    def stop(self):
        self._stop.set()
        self.status["running"] = False

    # -- main loop -------------------------------------------------------
    def _loop(self):
        while not self._stop.is_set():
            cfg = _cfg()
            try:
                if cfg.get("enabled"):
                    self._tick(cfg)
                else:
                    self.status["signal"] = {"state": "disabled"}
            except Exception as e:                      # a bot must not kill the desk
                self.status["last_error"] = "%s: %s" % (type(e).__name__, e)
                db.log_event("po3_error", "PO3 bot poll failed: %s" % e,
                             severity="warning")
            self.status["last_poll"] = time.time()
            self._stop.wait(max(5, int(cfg.get("poll_sec", 20))))

    def _tick(self, cfg):
        # The configured name is the GENERIC one ("XAUUSD"). Brokers list
        # variants -- XAUUSD+ on Vantage, XAUUSDz on Exness -- and asking for
        # the generic name returns no bars at all, which this bot reported
        # forever as "no_data" instead of as a misconfiguration.
        from . import market
        symbol = (market.resolve_symbol(cfg.get("symbol", "XAUUSD"))
                  or cfg.get("symbol", "XAUUSD"))
        self.status["symbol"] = symbol
        offset_h = server_offset_hours(symbol)
        if offset_h is None:
            offset_h = self._last_offset_h
            if offset_h is None:
                self.status["signal"] = {
                    "state": "market_closed",
                    "detail": "no fresh ticks for %s - cannot establish the "
                              "server clock" % symbol}
                self.status["offset_h"] = None
                return
        else:
            self._last_offset_h = offset_h
        self.status["offset_h"] = offset_h
        flat_hour = cfg.get("flat_hour_utc", 20)

        # enough M1 bars to cover a full UTC day plus the server offset
        bars = mt5c.rates(symbol, "M1", 1800)
        if not bars or len(bars) < 10:
            self.status["signal"] = {
                "state": "no_data",
                "detail": "no M1 bars for %s - is that name right for this "
                          "broker?" % symbol}
            return
        bars = bars[:-1]        # DROP the forming bar - never decide on an open bar

        # Market-closed guard. Over a weekend the newest bar is Friday's close,
        # and detect() would happily re-evaluate Friday's setup every 20 seconds.
        bar_age_min = (time.time() - (bars[-1]["time"] - offset_h * 3600)) / 60.0
        if bar_age_min > cfg.get("max_bar_age_min", 10):
            self.status["signal"] = {
                "state": "market_closed",
                "detail": "newest M1 bar is %.0f min old - market looks closed" % bar_age_min}
            return

        live = open_trade()
        if live:
            self._manage(live, bars, offset_h, flat_hour, cfg)
            return

        sig = detect(bars, offset_h, cfg)
        self.status["signal"] = sig
        if sig.get("state") != "signal":
            return

        # one trade per UTC day
        day = utc_dt(sig["entry_ts"], offset_h).date().isoformat()
        if any(t["day"] == day for t in get_trades(50)):
            self.status["signal"] = dict(sig, state="already_traded_today")
            return

        # Freshness guard. sig["entry"] is a historical bar's open. If the desk was
        # down when the setup fired, taking it now would backfill an entry at a
        # price from hours ago and walk it straight to its exit - a trade the bot
        # never actually watched. The shadow record is only worth anything if every
        # row in it was tradable at the moment it was recorded.
        age_min = (time.time() - (sig["entry_ts"] - offset_h * 3600)) / 60.0
        if age_min > cfg.get("max_signal_age_min", 15):
            self.status["signal"] = dict(
                sig, state="signal_stale",
                detail="setup fired %.0f min ago, past the %d min freshness limit - "
                       "logged as missed rather than backfilled"
                       % (age_min, cfg.get("max_signal_age_min", 15)))
            return

        risk = sig["risk_price"]
        if not (cfg.get("min_risk", 1.0) <= risk <= cfg.get("max_risk", 40.0)):
            self.status["signal"] = dict(sig, state="risk_out_of_band")
            return

        self._enter(sig, day, cfg, symbol)

    # -- entry -----------------------------------------------------------
    def _enter(self, sig, day, cfg, symbol):
        mode = cfg.get("mode", "paper")
        side = sig["side"]
        lots = size_lots(symbol, side, sig["entry"], sig["sl"],
                         cfg.get("risk_usd", 250.0), cfg.get("max_lots", 0.5))
        if lots < 0.01:
            self.status["blocked"] = "sized below the 0.01 minimum lot"
            return

        ticket = None
        if mode == "live":
            blocked = self._live_gate(symbol, side, lots, sig, cfg)
            if blocked:
                self.status["blocked"] = blocked
                db.log_event("po3_blocked", "PO3 live entry blocked: %s" % blocked,
                             severity="warning", symbol=symbol)
                return
            res = mt5c.place_order(symbol, side, lots, sl=sig["sl"], tp=sig["tp"],
                                   magic=MAGIC, comment=COMMENT)
            if not res or not res.get("ok"):
                self.status["blocked"] = "MT5 rejected the order: %s" % (res or {}).get("error")
                db.log_event("po3_error", self.status["blocked"], severity="warning",
                             symbol=symbol)
                return
            ticket = res.get("ticket")

        self.status["blocked"] = None
        rid = record(day=day, mode=mode, symbol=symbol, side=side, lots=lots,
                     entry_ts=sig["entry_ts"], entry=sig["entry"], sl=sig["sl"],
                     tp=sig["tp"], risk_price=sig["risk_price"], ticket=ticket,
                     status="open")
        db.log_event("po3_entry",
                     "PO3 %s %s %s %.2f lots @ %.2f (SL %.2f / TP %.2f, risk $%.0f)"
                     % (mode.upper(), side, symbol, lots, sig["entry"], sig["sl"],
                        sig["tp"], cfg.get("risk_usd", 250.0)),
                     severity="info", symbol=symbol, details=sig)
        return rid

    def _live_gate(self, symbol, side, lots, sig, cfg):
        """Every reason a real order must not go out. Returns a string, or None."""
        if ks.is_active():
            return "kill switch is armed"
        acct = mt5c.account()
        if not acct:
            return "no MT5 account"
        if not acct.get("is_demo") and not cfg.get("allow_real_account"):
            return ("account %s is NOT a demo/sim account and po3.allow_real_account "
                    "is false" % acct.get("login"))

        # Bind to ONE login. This terminal gets switched between accounts, and this
        # desk's rules are configured for a specific one - a $50k account's limits
        # applied to a $5k balance size real risk off numbers that do not describe
        # the account being traded. Blank = adopt whatever is connected.
        want = str(cfg.get("account_login") or "").strip()
        login = str(acct.get("login") or "")
        if want and login and want != login:
            return ("po3.account_login is %s but MT5 is on %s (%s) - refusing to "
                    "trade against the wrong account" % (want, login, acct.get("server")))

        sl_risk = abs(mt5c.calc_profit(symbol, side, lots, sig["entry"], sig["sl"]) or 0)
        try:
            # This desk has no prop-firm rules, so the gate is the user's OWN
            # limits from Risk Rules. Same principle: if the check itself
            # fails, refuse rather than trade blind.
            from datetime import datetime, timedelta
            settings = db.get_settings()
            positions = mt5c.positions() or []
            deals = mt5c.deals(datetime.now() - timedelta(days=7)) or []
            res = riskmod.validate_trade(symbol, side, lots, sig["sl"], sig["tp"],
                                         acct, positions, stats.daily_buckets(deals),
                                         settings)
            blocks = [c["message"] for c in res["checks"] if c["status"] == "block"]
            if blocks:
                return " | ".join(blocks)
        except Exception as e:
            return "risk check failed (%s) - refusing to trade blind" % e
        return None

    # -- management ------------------------------------------------------
    def _manage(self, t, bars, offset_h, flat_hour, cfg):
        after = [b for b in bars if b["time"] > t["entry_ts"]]
        if not after:
            return
        exit_px, reason, exit_ts = walk_exit(
            after, t["side"], t["sl"], t["tp"], offset_h, flat_hour)
        if exit_px is None:
            self.status["signal"] = {"state": "in_trade", "trade": t}
            return

        gross = (exit_px - t["entry"]) if t["side"] == "buy" else (t["entry"] - exit_px)
        pnl_per_lot = gross * CONTRACT_OZ
        pnl_usd = pnl_per_lot * (t["lots"] or 0)
        r = gross / t["risk_price"] if t["risk_price"] else 0.0
        close_record(t["id"], exit_ts, exit_px, reason, pnl_per_lot, pnl_usd, r)
        db.log_event("po3_exit",
                     "PO3 %s %s closed %s @ %.2f - %+.2fR, %+.2f $/lot"
                     % (t["mode"].upper(), t["side"], reason, exit_px, r, pnl_per_lot),
                     severity="info", symbol=t["symbol"])
        self.status["signal"] = {"state": "flat", "last_exit": reason}
        # a LIVE position is closed by its own broker-side SL/TP, not by us here;
        # this only reconciles the shadow record.

    # -- reporting -------------------------------------------------------
    def summary(self):
        rows = [t for t in get_trades(500) if t["status"] == "closed"]
        out = {"n": len(rows), "paper": {}, "live": {}}
        for mode in ("paper", "live"):
            m = [t for t in rows if t["mode"] == mode]
            if not m:
                out[mode] = {"n": 0}
                continue
            wins = [t for t in m if (t["pnl_per_lot"] or 0) > 0]
            gp = sum(t["pnl_per_lot"] for t in wins)
            gl = -sum(t["pnl_per_lot"] for t in m if (t["pnl_per_lot"] or 0) <= 0)
            out[mode] = {
                "n": len(m),
                "win_pct": round(100.0 * len(wins) / len(m), 1),
                "net_per_lot": round(sum(t["pnl_per_lot"] or 0 for t in m), 2),
                "net_usd": round(sum(t["pnl_usd"] or 0 for t in m), 2),
                "net_R": round(sum(t["r"] or 0 for t in m), 2),
                "PF": round(gp / gl, 3) if gl > 0 else None,
            }
        # the number that matters: does live behaviour match the research?
        out["backtest_reference"] = {"PF": 1.233, "win_pct": 36.1, "n": 366,
                                     "verdict": "failed both null tests - paper only"}
        return out


bot = Po3Bot()
