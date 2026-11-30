"""EMA 9/15 crossover pullback bot.

The strategy from Downloads/ema-cross-algo, ported here so the desk can take
entries on it. The signal maths is a straight port of `ema_algo.compute_signal`
— same EMA seeding, same Wilder ATR, same angle normalisation, same pullback
and body tests. Changing the numbers here would mean the dashboard traded
something other than the algo that was tested.

The rules, all on CLOSED bars only:

  regime    EMA9 vs EMA15 on close     long if fast>slow, short if fast<slow
  angle     atan(slope_per_bar / (ATR * angle_scale)) >= 30 degrees
            A chart's visual angle depends on axis scaling, so "30 degrees" is
            meaningless as drawn. This normalises EMA slope by volatility and
            then by `angle_scale` (0.26 = the reference chart's height-per-bar
            in ATR), which maps "30 deg" to the fast EMA rising ~0.15 ATR/bar.
  pullback  within the last K bars price came back and TOUCHED the fast EMA
  trigger   the signal bar is a strong candle in the trend direction, closing
            beyond the fast EMA and beyond the prior bar's extreme
  stop      swing low/high of the last K bars, padded by sl_buf * ATR
  target    RR * risk  (2.0 -> the "1:2")

One position per symbol, no averaging down, re-entry only after flat.

HONESTY: the parent project is recorded as **demo-only with a thin edge**. This
ships disabled and in paper mode, and the live gate refuses a non-demo account
unless explicitly unlocked — twice.
"""
import json
import math
import threading
import time
from datetime import datetime, timedelta

from . import database as db
from . import killswitch as ks
from . import mt5_client as mt5c
from . import risk as riskmod
from . import stats

MAGIC = 569001          # EMA bot on this desk. See the magic register in memory.

DEFAULTS = {
    "enabled": False,
    "mode": "paper",              # paper | live
    "symbols": "XAUUSD",          # comma separated; resolved to broker names
    "timeframe": "M5",
    "ema_fast": 9,
    "ema_slow": 15,
    "atr_len": 14,
    "slope_lb": 5,
    "angle_min": 30.0,
    "angle_scale": 0.26,
    "pullback_k": 6,
    "touch_tol": 0.30,
    "body_min": 0.50,
    "sl_buf": 0.25,
    "rr": 2.0,
    "max_risk_atr": 4.0,
    "risk_usd": 10.0,
    "max_lots": 0.05,
    "poll_sec": 20,
    "account_login": "",
    "allow_real_account": False,
    "max_bar_age_min": 10,
}


def cfg():
    c = dict(DEFAULTS)
    c.update(db.get_settings().get("ema", {}) or {})
    return c


# ---------------------------------------------------------------- indicators
# ported verbatim from ema_algo.py so the signal is identical

def ema_series(values, period):
    """Standard EMA, seeded with the SMA of the first `period` values."""
    if len(values) < period:
        return [None] * len(values)
    k = 2.0 / (period + 1.0)
    out = [None] * len(values)
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def atr_series(highs, lows, closes, period):
    """Wilder ATR."""
    n = len(closes)
    tr = [None] * n
    for i in range(n):
        tr[i] = (highs[i] - lows[i]) if i == 0 else max(
            highs[i] - lows[i], abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]))
    out = [None] * n
    if n < period + 1:
        return out
    prev = sum(tr[1:period + 1]) / period
    out[period] = prev
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def compute_signal(bars, c):
    """bars: closed bars oldest->newest. Signal is evaluated on bars[-1]."""
    need = max(c["ema_slow"], c["atr_len"]) + c["slope_lb"] + c["pullback_k"] + 5
    if len(bars) < need:
        return None
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    opens = [b["open"] for b in bars]

    ef = ema_series(closes, c["ema_fast"])
    es = ema_series(closes, c["ema_slow"])
    at = atr_series(highs, lows, closes, c["atr_len"])

    s = len(bars) - 1
    L = c["slope_lb"]
    if (ef[s] is None or es[s] is None or at[s] is None
            or ef[s - L] is None or at[s] <= 0):
        return None

    fast, slow, atr = ef[s], es[s], at[s]
    slope_per_bar = (ef[s] - ef[s - L]) / L
    angle = math.degrees(math.atan(slope_per_bar / (atr * c["angle_scale"])))

    o, h, l, cl = opens[s], highs[s], lows[s], closes[s]
    rng = max(h - l, 1e-9)
    body_frac = abs(cl - o) / rng
    prev_high, prev_low = highs[s - 1], lows[s - 1]

    K = c["pullback_k"]
    tol = c["touch_tol"] * atr
    swing_lo = min(lows[s - K:s + 1])
    swing_hi = max(highs[s - K:s + 1])

    base = {"time": bars[s]["time"], "close": cl,
            "ema_fast": round(fast, 5), "ema_slow": round(slow, 5),
            "atr": round(atr, 5), "angle": round(angle, 1),
            "body_frac": round(body_frac, 2),
            "regime": "long" if fast > slow else "short"}

    if fast > slow and angle >= c["angle_min"]:
        touched = any(lows[i] <= ef[i] + tol
                      for i in range(s - K, s + 1) if ef[i] is not None)
        strong = (cl > o and body_frac >= c["body_min"]
                  and cl > fast and cl > prev_high)
        if touched and strong:
            sl = swing_lo - c["sl_buf"] * atr
            risk = cl - sl
            if 0 < risk <= c["max_risk_atr"] * atr:
                return {**base, "direction": "LONG", "ref_entry": cl, "sl": sl,
                        "tp": cl + c["rr"] * risk, "risk": risk,
                        "reason": (f"bull cross, angle {angle:.0f}>="
                                   f"{c['angle_min']:.0f}, pullback to EMA, "
                                   "strong green")}
        base["blocked"] = _why_blocked(touched, strong, "long")

    if fast < slow and angle <= -c["angle_min"]:
        touched = any(highs[i] >= ef[i] - tol
                      for i in range(s - K, s + 1) if ef[i] is not None)
        strong = (cl < o and body_frac >= c["body_min"]
                  and cl < fast and cl < prev_low)
        if touched and strong:
            sl = swing_hi + c["sl_buf"] * atr
            risk = sl - cl
            if 0 < risk <= c["max_risk_atr"] * atr:
                return {**base, "direction": "SHORT", "ref_entry": cl, "sl": sl,
                        "tp": cl - c["rr"] * risk, "risk": risk,
                        "reason": (f"bear cross, angle {angle:.0f}<=-"
                                   f"{c['angle_min']:.0f}, pullback to EMA, "
                                   "strong red")}
        base["blocked"] = _why_blocked(touched, strong, "short")

    if "blocked" not in base:
        base["blocked"] = ("angle {:.0f} below the {:.0f} threshold"
                           .format(abs(angle), c["angle_min"]))
    return {**base, "direction": None}


def _why_blocked(touched, strong, side):
    if not touched:
        return "no pullback to the fast EMA yet"
    if not strong:
        return f"no strong {'green' if side == 'long' else 'red'} trigger candle"
    return "risk outside the allowed ATR band"


# ---------------------------------------------------------------- persistence

def record(**kw):
    cols = list(kw)
    with db._lock:
        cur = db.connect().execute(
            "INSERT INTO ema_trades(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [kw[k] for k in cols])
        db.connect().commit()
        return cur.lastrowid


def close_record(rid, exit_ts, exit_px, reason, pnl_usd, r):
    with db._lock:
        db.connect().execute(
            "UPDATE ema_trades SET exit_ts=?, exit=?, reason=?, pnl_usd=?, r=?, "
            "status='closed' WHERE id=?",
            (exit_ts, exit_px, reason, pnl_usd, r, rid))
        db.connect().commit()


def get_trades(limit=200):
    with db._lock:
        cur = db.connect().execute(
            "SELECT id,day,mode,symbol,side,lots,entry_ts,entry,sl,tp,exit_ts,"
            "exit,reason,pnl_usd,r,ticket,status FROM ema_trades "
            "ORDER BY id DESC LIMIT ?", (limit,))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def open_trades():
    return [t for t in get_trades(50) if t["status"] == "open"]


def size_lots(symbol, side, entry, sl, risk_usd, max_lots):
    """Lots such that a stop-out costs about `risk_usd`. Priced by the server."""
    info = mt5c.symbol_info(symbol)
    if not info:
        return None
    per_lot = mt5c.calc_profit(symbol, side, 1.0, entry, sl)
    if not per_lot:
        return None
    lots = abs(risk_usd / per_lot)
    step = info["volume_step"] or 0.01
    lots = int(lots / step) * step
    lots = max(info["volume_min"], min(lots, max_lots, info["volume_max"] or max_lots))
    return round(lots, 8)


# ---------------------------------------------------------------- the bot

class EmaBot:
    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self.status = {"running": False, "last_poll": None, "signals": {},
                       "last_error": None}

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="ema-bot")
        self._thread.start()
        self.status["running"] = True

    def stop(self):
        self._stop.set()
        self.status["running"] = False

    def _loop(self):
        while not self._stop.is_set():
            c = cfg()
            try:
                if c.get("enabled"):
                    self._tick(c)
            except Exception as e:
                self.status["last_error"] = f"{type(e).__name__}: {e}"
            self._stop.wait(max(5, int(c.get("poll_sec") or 20)))

    def _symbols(self, c):
        raw = [s.strip() for s in str(c.get("symbols") or "").split(",") if s.strip()]
        out = []
        for s in raw:
            try:
                from . import market
                out.append(market.resolve_symbol(s))
            except Exception:
                out.append(s)
        return out

    def _tick(self, c):
        self.status["last_poll"] = time.time()
        for symbol in self._symbols(c):
            bars = mt5c.rates(symbol, c["timeframe"], 300)
            if not bars or len(bars) < 60:
                self.status["signals"][symbol] = {"state": "no data"}
                continue
            # drop the forming bar: the strategy is defined on CLOSED bars
            closed = bars[:-1]
            age_min = (time.time() - closed[-1]["time"]) / 60.0
            if age_min > float(c.get("max_bar_age_min") or 10):
                self.status["signals"][symbol] = {
                    "state": "stale", "age_min": round(age_min, 1)}
                continue
            sig = compute_signal(closed, c)
            if not sig:
                self.status["signals"][symbol] = {"state": "warming up"}
                continue
            self.status["signals"][symbol] = sig
            if sig.get("direction") and not self._has_open(symbol):
                self._enter(symbol, sig, c)

    def _has_open(self, symbol):
        if any(t["symbol"] == symbol for t in open_trades()):
            return True
        for p in (mt5c.positions() or []):
            if p["symbol"] == symbol and p["magic"] == MAGIC:
                return True
        return False

    def _enter(self, symbol, sig, c):
        side = "buy" if sig["direction"] == "LONG" else "sell"
        info = mt5c.symbol_info(symbol)
        if not info:
            return
        entry = info["ask"] if side == "buy" else info["bid"]
        lots = size_lots(symbol, side, entry, sig["sl"],
                         float(c["risk_usd"]), float(c["max_lots"]))
        if not lots:
            return

        mode = c.get("mode", "paper")
        ticket = None
        if mode == "live":
            block = self._live_gate(symbol, side, lots, sig, c)
            if block:
                db.log_event("ema_blocked",
                             f"EMA {sig['direction']} {symbol} not sent: {block}",
                             severity="warning", symbol=symbol)
                return
            ok, msg, det = mt5c.place_order(symbol, side, lots, sl=sig["sl"],
                                            tp=sig["tp"], magic=MAGIC,
                                            comment="ema915")
            if not ok:
                db.log_event("ema_order_failed",
                             f"EMA {side} {symbol} rejected: {msg}",
                             severity="warning", symbol=symbol)
                return
            ticket = (det or {}).get("order")
            entry = (det or {}).get("price", entry)

        rid = record(day=datetime.utcnow().strftime("%Y-%m-%d"), mode=mode,
                     symbol=symbol, side=side, lots=lots,
                     entry_ts=time.time(), entry=entry, sl=sig["sl"],
                     tp=sig["tp"], ticket=ticket, status="open",
                     angle=sig["angle"], atr=sig["atr"])
        db.log_event("ema_entry",
                     f"EMA {mode.upper()} {sig['direction']} {symbol} {lots} lots "
                     f"@ {entry:.5f} (SL {sig['sl']:.5f} / TP {sig['tp']:.5f}, "
                     f"angle {sig['angle']:.0f})",
                     severity="info", symbol=symbol, details=sig)
        return rid

    def _live_gate(self, symbol, side, lots, sig, c):
        """Every reason a real order must not go out. Returns a string or None."""
        if ks.is_active():
            return "kill switch is armed"
        acct = mt5c.account()
        if not acct:
            return "no MT5 account"
        if not acct.get("is_demo") and not c.get("allow_real_account"):
            return (f"account {acct.get('login')} is NOT a demo account and "
                    "ema.allow_real_account is false")
        want = str(c.get("account_login") or "").strip()
        login = str(acct.get("login") or "")
        if want and login and want != login:
            return (f"ema.account_login is {want} but MT5 is on {login} "
                    f"({acct.get('server')}) — refusing the wrong account")
        try:
            deals = mt5c.deals(datetime.now() - timedelta(days=7)) or []
            res = riskmod.validate_trade(symbol, side, lots, sig["sl"], sig["tp"],
                                         acct, mt5c.positions() or [],
                                         stats.daily_buckets(deals),
                                         db.get_settings())
            blocks = [x["message"] for x in res["checks"] if x["status"] == "block"]
            if blocks:
                return " | ".join(blocks)
        except Exception as e:
            return f"risk check failed ({e}) — refusing to trade blind"
        return None

    def summary(self):
        rows = [t for t in get_trades(500) if t["status"] == "closed"]
        if not rows:
            return {"trades": 0}
        wins = [t for t in rows if (t["pnl_usd"] or 0) > 0]
        gross_w = sum(t["pnl_usd"] or 0 for t in wins)
        gross_l = abs(sum(t["pnl_usd"] or 0 for t in rows if (t["pnl_usd"] or 0) < 0))
        return {
            "trades": len(rows),
            "win_rate": round(len(wins) / len(rows) * 100, 1),
            "net_usd": round(sum(t["pnl_usd"] or 0 for t in rows), 2),
            "net_r": round(sum(t["r"] or 0 for t in rows), 2),
            "profit_factor": round(gross_w / gross_l, 2) if gross_l else None,
        }


bot = EmaBot()
